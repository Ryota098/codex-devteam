#!/usr/bin/env python3
"""役割の返答が終わった時点で、次アクションの書き忘れを補い、貼付け文をコピーする

Claude CodeとCodexのStopフックから呼ばれる。操作の拒否や工程の管理には使わない
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, NamedTuple, Optional


MARKER = "即時次アクション"
FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
# 見出しや太字の装飾を除いた行頭だけを目印とみなし、文中の言及は無視する
MARKER_LINE = re.compile(r"^[\s#*_`\-・]*" + MARKER + r"[\s*_`]*(?:[:：](.*))?$")
# 貼付け文が要らない宛先
NO_PROMPT_DESTINATION = re.compile(r"^(?:なし|不要|オーナー)")
# オーナーへのコミットの依頼。「コミット済み」「コミットは不要」などは依頼とみなさない
COMMIT_REQUEST = re.compile(r"^オーナー.*コミット(?!は?(?:不要|しない|せず|済み))", re.DOTALL)
# Codexの会話記録に残る役割開始。文書中の言及と区別するため、発言の先頭だけを見る
CODEX_ROLE_START = re.compile(rb'"\$(?:pm|tl|implementer|auditor)\b')
CODEX_HOOK_COMMAND = '"$HOME/.ai-devteam/bin/next-action" --provider codex'

ASK_FOR_ACTION = """直前の返答に`即時次アクション:`の行がありません。直前の内容は繰り返さず、次のどれか1つだけを出力してください。
- 別の担当へ渡す場合: `即時次アクション: 既存の実装担当セッションへ貼り付け`のように貼付け先を書き、直後のtextコードブロックへ貼付け文だけを入れる
- オーナーの操作や判断を待つ場合: `即時次アクション: オーナー（してほしいことと、終わったら返す言葉）`
- 次の担当が不要な場合: `即時次アクション: なし（理由）`"""
ASK_FOR_PROMPT = """`即時次アクション`に貼付け文のコードブロックがありません。直前の内容は繰り返さず、`即時次アクション:`の行と、そのまま貼り付けられるtextコードブロックだけを出力してください。"""

ASK_FOR_COMMIT_MESSAGE = """オーナーにコミットを頼むときは、日本語のコミット文が必要です。直前の内容は繰り返さず、`即時次アクション:`の行と、コミット文だけを入れたtextコードブロックを出力してください。コミットの依頼ではない場合は、`即時次アクション:`の行だけをもう一度出力してください。"""


class Block(NamedTuple):
    start: int
    end: int
    lines: List[str]


class NextAction(NamedTuple):
    destination: str
    prompt: Optional[str]
    others: int


def parse_blocks(lines: list[str]) -> list[Block]:
    """コードブロックを取り出す。閉じ忘れは末尾までを1つとみなす"""
    blocks: list[Block] = []
    index = 0
    while index < len(lines):
        opening = FENCE.match(lines[index])
        if not opening or (opening.group(2)[0] == "`" and "`" in opening.group(3)):
            index += 1
            continue
        indent, fence = len(opening.group(1)), opening.group(2)
        closing = re.compile(r"^\s*" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")
        end = index + 1
        while end < len(lines) and not closing.match(lines[end]):
            end += 1
        content = [line[indent:] if not line[:indent].strip() else line for line in lines[index + 1 : end]]
        blocks.append(Block(index, end, content))
        index = end + 1
    return blocks


def clean(text: str) -> str:
    return text.strip(" \t*_`#:：")


def find_next_action(message: str) -> NextAction | None:
    """返答の最後にある次アクションから、宛先と貼付け文を取り出す"""
    lines = message.splitlines()
    blocks = parse_blocks(lines)

    def in_block(number: int) -> bool:
        return any(block.start <= number <= block.end for block in blocks)

    markers = [number for number, line in enumerate(lines) if MARKER_LINE.match(line) and not in_block(number)]
    if markers:
        marker = markers[-1]
        following = [block for block in blocks if block.start > marker]
        destination = clean(MARKER_LINE.match(lines[marker]).group(1) or "")
        if not destination:
            limit = following[0].start if following else len(lines)
            destination = next((clean(line) for line in lines[marker + 1 : limit] if clean(line)), "")
        prompt = "\n".join(following[0].lines).strip("\n") if following else ""
        return NextAction(destination, prompt or None, max(len(following) - 1, 0))

    # 旧テンプレートは目印の行をコードブロックの先頭に置いていた
    for block in reversed(blocks):
        content = "\n".join(block.lines).strip("\n").splitlines()
        matched = MARKER_LINE.match(content[0]) if content else None
        if matched:
            prompt = "\n".join(content[1:]).strip("\n")
            return NextAction(clean(matched.group(1) or ""), prompt or None, 0)
    return None


def copy_to_clipboard(text: str) -> bool:
    command = shutil.which("pbcopy")
    if command is None:
        return False
    # 文字コードを明示しないと、日本語が空のままコピーされる
    environment = {**os.environ, "LC_ALL": "en_US.UTF-8"}
    try:
        result = subprocess.run([command], input=text.encode("utf-8"), env=environment, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def is_codex_role_session(transcript: Any) -> bool:
    """Codexのフックは全セッションで動くため、役割を開始した会話だけを対象にする"""
    if not isinstance(transcript, str) or not transcript:
        return False
    try:
        with open(os.path.expanduser(transcript), "rb") as stream:
            return any(CODEX_ROLE_START.search(line) for line in stream)
    except OSError:
        return False


def review(event: dict[str, Any], provider: str) -> dict[str, Any] | None:
    """Stopフックの応答を返す。何もしないときはNoneを返す"""
    message = event.get("last_assistant_message")
    if not isinstance(message, str) or not message.strip():
        return None

    action = find_next_action(message)
    commit = bool(action and COMMIT_REQUEST.match(action.destination))
    if action and action.prompt:
        kind = "コミット文" if commit else "貼付け文"
        if not copy_to_clipboard(action.prompt):
            return {"systemMessage": f"{kind}を自動でコピーできませんでした。表示された文を手動でコピーしてください"}
        others = f"（ほかに{action.others}件あります）" if action.others else ""
        return {"systemMessage": f"{kind}をコピーしました: {action.destination[:120] or '宛先の記載なし'}{others}"}
    if action and NO_PROMPT_DESTINATION.match(action.destination) and not commit:
        return None

    # 一度補ってもらった後や、裏で作業が続いている間は引き止めない
    if event.get("stop_hook_active") or event.get("background_tasks"):
        return None
    if provider == "codex" and not is_codex_role_session(event.get("transcript_path")):
        return None
    if commit:
        return {"decision": "block", "reason": ASK_FOR_COMMIT_MESSAGE}
    return {"decision": "block", "reason": ASK_FOR_PROMPT if action else ASK_FOR_ACTION}


def install_codex_hook(path: Path) -> None:
    """既存のフックを残したまま、CodexのStopフックへ1件だけ追加する"""
    value: Any = {}
    if path.is_file():
        try:
            value = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as error:
            raise ValueError(f"JSONを解析できないため変更しません: {path}: {error}") from error
    hooks = value.setdefault("hooks", {}) if isinstance(value, dict) else None
    groups = hooks.setdefault("Stop", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        raise ValueError(f"想定した形式ではないため変更しません: {path}")

    installed = any(
        isinstance(hook, dict) and hook.get("command") == CODEX_HOOK_COMMAND
        for group in groups
        if isinstance(group, dict)
        for hook in group.get("hooks") or []
    )
    if installed:
        print(f"next-action hook: already installed -> {path}")
        return

    groups.append({"hooks": [{"type": "command", "command": CODEX_HOOK_COMMAND, "timeout": 10}]})
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.next-action.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shutil.copy2(path, path.with_name(f"{path.name}.next-action-backup-{stamp}"))
        shutil.copymode(path, temporary)
    os.replace(temporary, path)
    print(f"next-action hook: installed -> {path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="次アクションの書き忘れ確認と貼付け文のコピーを行う")
    parser.add_argument("--provider", choices=("claude", "codex"), help="Stopフックとして動くときの呼出し元")
    parser.add_argument("--install-codex", type=Path, metavar="HOOKS_JSON", help="Codexのhooks.jsonへ登録する")
    args = parser.parse_args(argv)

    if args.install_codex:
        try:
            install_codex_hook(args.install_codex.expanduser().resolve())
        except (OSError, ValueError) as error:
            print(f"next-action hook: FAIL\n{error}", file=sys.stderr)
            return 1
        return 0
    if not args.provider:
        parser.error("--provider か --install-codex を指定してください")

    # 補助機能の不具合で会話を止めないよう、読み取れない入力は何もせず終える
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except ValueError:
        return 0
    response = review(event, args.provider) if isinstance(event, dict) else None
    if response:
        print(json.dumps(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
