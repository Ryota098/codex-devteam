from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "next_action.py"
HOOK_COMMAND = '"$HOME/.ai-devteam/bin/next-action" --provider'
PROMPT = "login/task-03の監査是正を継続してください。\n読む資料: docs/flow/login/task-03/instruction.md"
HANDOFF = f"確認しました。\n\n即時次アクション: 既存の実装担当セッションへ貼り付け\n\n```text\n{PROMPT}\n```\n"
ROLE_COMMAND = "<command-message>pm</command-message>\n<command-name>/pm</command-name>\n<command-args>確認して</command-args>"


class NextActionTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.clipboard = self.root / "clipboard.txt"
        self.locale = self.root / "locale.txt"
        self.sessions = itertools.count(1)
        (self.root / "tmp").mkdir()
        # 実際のクリップボードを書き換えないよう、同名の偽コマンドを先に見せる
        fake = self.root / "bin" / "pbcopy"
        fake.parent.mkdir()
        fake.write_text(f'#!/bin/sh\ncat > "{self.clipboard}"\nprintf %s "$LC_ALL" > "{self.locale}"\n', encoding="utf-8")
        fake.chmod(0o755)
        # 記録と重複判定の目印を、実際のホームと一時フォルダへ残さない
        self.environment = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root / "tmp"),
        }

    def transcript(self, provider: str, started: bool = True) -> str:
        """役割を始めた会話、または役割名に触れただけの会話の記録を作る"""
        path = self.root / f"{provider}-{'role' if started else 'ordinary'}.jsonl"
        if provider == "claude":
            # 道具の出力に含まれる場合は引用符が逃がされるため、役割の開始とは一致しない
            quoted = {"type": "user", "message": {"content": [{"type": "tool_result", "content": json.dumps({"content": ROLE_COMMAND})}]}}
            records = [{"type": "user", "message": {"role": "user", "content": ROLE_COMMAND}}] if started else [quoted]
        else:
            text = "$pm docs/flow/loginを確認して" if started else "この文書の$pmとは何ですか"
            records = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}]
        lines = [json.dumps(record, ensure_ascii=False, separators=(",", ":")) for record in records]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def run_hook(self, message: object, provider: str = "claude", **event: object) -> dict[str, object]:
        payload = {
            "hook_event_name": "Stop",
            "session_id": f"session-{next(self.sessions)}",
            "transcript_path": self.transcript(provider),
            "last_assistant_message": message,
            **event,
        }
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--provider", provider],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            encoding="utf-8",
            env=self.environment,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout else {}

    def copied(self) -> str | None:
        return self.clipboard.read_text(encoding="utf-8") if self.clipboard.exists() else None

    def test_prompt_is_copied_and_destination_is_shown(self) -> None:
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                self.clipboard.unlink(missing_ok=True)
                response = self.run_hook(HANDOFF, provider)
                self.assertEqual(self.copied(), PROMPT)
                self.assertEqual(self.locale.read_text(encoding="utf-8"), "en_US.UTF-8")
                self.assertIn("既存の実装担当セッションへ貼り付け", response["systemMessage"])
                self.assertNotIn("decision", response)

    def test_decorated_and_split_marker_lines_are_recognized(self) -> None:
        for marker in (
            "**即時次アクション**: 既存PMセッションへ",
            "### 即時次アクション\n\n貼付け先: 既存PMセッション",
            "`即時次アクション：既存PMセッションへ`",
        ):
            with self.subTest(marker=marker):
                self.clipboard.unlink(missing_ok=True)
                response = self.run_hook(f"{marker}\n\n```text\n{PROMPT}\n```")
                self.assertEqual(self.copied(), PROMPT)
                self.assertIn("既存PMセッション", response["systemMessage"])

    def test_old_template_with_marker_inside_the_block_is_still_copied(self) -> None:
        self.run_hook(f"```text\n即時次アクション: 既存PMセッションへ貼り付け\n\n{PROMPT}\n```")
        self.assertEqual(self.copied(), PROMPT)

    def test_prompt_containing_code_and_marker_text_is_copied_whole(self) -> None:
        prompt = "次を実行してください。\n```sh\nnpm test\n```\n即時次アクション: の行を付けて返してください。"
        self.run_hook(f"即時次アクション: 既存の実装担当セッションへ貼り付け\n\n````text\n{prompt}\n````")
        self.assertEqual(self.copied(), prompt)

    def test_earlier_code_is_not_mistaken_for_the_prompt(self) -> None:
        self.run_hook(
            f"```sh\ngit log\n```\n\n即時次アクション: 既存PMセッションへ\n\n```text\n{PROMPT}\n```"
        )
        self.assertEqual(self.copied(), PROMPT)

    def test_missing_next_action_is_requested_only_once(self) -> None:
        for provider in ("claude", "codex"):
            with self.subTest(provider=provider):
                response = self.run_hook("実装が終わりました。", provider)
                self.assertEqual(response["decision"], "block")
                self.assertIn("即時次アクション: なし", response["reason"])
                self.assertEqual(self.run_hook("実装が終わりました。", provider, stop_hook_active=True), {})
        self.assertIsNone(self.copied())

    def test_mentioning_the_marker_in_a_sentence_does_not_count(self) -> None:
        self.assertEqual(self.run_hook("あとで即時次アクションを書きます。")["decision"], "block")

    def test_missing_prompt_body_is_requested(self) -> None:
        response = self.run_hook("即時次アクション: 既存の実装担当セッションへ貼り付け")
        self.assertEqual(response["decision"], "block")
        self.assertIn("コードブロックがありません", response["reason"])

    def test_owner_action_and_no_action_end_quietly(self) -> None:
        for destination in (
            "なし（質問への回答のみ）",
            "オーナー（A案かB案かを返信）",
            "オーナー（コミット済みなので、監査結果を待ってください）",
            "オーナー（今回はコミット不要です。画面を確認してください）",
        ):
            with self.subTest(destination=destination):
                self.assertEqual(self.run_hook(f"回答です。\n\n即時次アクション: {destination}"), {})
        self.assertIsNone(self.copied())

    def test_commit_request_without_a_message_is_asked_for_once(self) -> None:
        request = "即時次アクション: オーナー（今回の19ファイルをコミットし、「コミットしました」と返してください。pushは監査後です）"
        response = self.run_hook(f"検証が終わりました。\n\n{request}")
        self.assertEqual(response["decision"], "block")
        self.assertIn("日本語のコミット文", response["reason"])
        self.assertEqual(self.run_hook(request, stop_hook_active=True), {})
        self.assertIsNone(self.copied())

    def test_commit_message_is_copied_alone(self) -> None:
        response = self.run_hook(
            "即時次アクション: オーナー（19ファイルをコミットし、「コミットしました」と返してください）\n\n```text\n公開版を全環境で共通にする\n```"
        )
        self.assertEqual(self.copied(), "公開版を全環境で共通にする")
        self.assertIn("コミット文をコピーしました", response["systemMessage"])

    def test_text_the_owner_must_paste_is_asked_for_and_then_copied(self) -> None:
        for request in (
            "即時次アクション: オーナー（まだなら、1つ前の返事の文を実装担当へ貼ってください）",
            "即時次アクション: オーナー（上のコマンドを実行し、結果を返してください）",
        ):
            with self.subTest(request=request):
                response = self.run_hook(request)
                self.assertEqual(response["decision"], "block")
                self.assertIn("同じ文を入れ直してください", response["reason"])
        response = self.run_hook("即時次アクション: オーナー（次のコマンドを実行し、結果を返してください）\n\n```sh\nnpm run build\n```")
        self.assertEqual(self.copied(), "npm run build")
        self.assertIn("貼付け文をコピーしました", response["systemMessage"])

    def test_waiting_for_background_work_is_not_interrupted(self) -> None:
        self.assertEqual(self.run_hook("調査中です。", background_tasks=[{"id": "1", "status": "running"}]), {})

    def test_ordinary_sessions_are_left_alone(self) -> None:
        for provider in ("claude", "codex"):
            for transcript in (self.transcript(provider, started=False), None, str(self.root / "missing.jsonl")):
                with self.subTest(provider=provider, transcript=transcript):
                    self.assertEqual(self.run_hook(HANDOFF, provider, transcript_path=transcript), {})
                    self.assertEqual(self.run_hook("説明です。", provider, transcript_path=transcript), {})
        self.assertIsNone(self.copied())
        self.assertFalse((self.root / "home").exists())

    def test_subagent_replies_are_ignored(self) -> None:
        self.assertEqual(self.run_hook("調べました。", agent_id="agent-1"), {})

    def test_two_registrations_for_the_same_reply_act_once(self) -> None:
        first = self.run_hook(HANDOFF, session_id="same")
        self.assertIn("貼付け文をコピーしました", first["systemMessage"])
        self.assertEqual(self.run_hook(HANDOFF, session_id="same"), {})
        self.assertIn("systemMessage", self.run_hook(HANDOFF, session_id="other"))
        self.assertEqual(self.run_hook("終わりました。", session_id="same")["decision"], "block")
        self.assertEqual(self.run_hook("終わりました。", session_id="same"), {})

    def test_outcome_is_logged_without_the_reply_text(self) -> None:
        self.run_hook(HANDOFF, "codex", session_id="0123456789abcdef")
        self.run_hook("終わりました。", session_id="fedcba9876543210")
        lines = (self.root / "home" / ".ai-devteam" / "next-action.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual([line.split(" ", 1)[1] for line in lines], ["codex 01234567 copied", "claude fedcba98 asked"])

    def test_unreadable_input_never_stops_the_conversation(self) -> None:
        for raw in ("", "not json", "[]", '{"last_assistant_message": null}'):
            with self.subTest(raw=raw):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--provider", "claude"],
                    input=raw,
                    capture_output=True,
                    encoding="utf-8",
                    env=self.environment,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_hook_is_added_once_and_keeps_other_settings(self) -> None:
        for provider, option in (("claude", "--install-claude"), ("codex", "--install-codex")):
            with self.subTest(provider=provider):
                config = self.root / f"{provider}.json"
                other = {"hooks": [{"type": "command", "command": "./keep"}]}
                config.write_text(json.dumps({"hooks": {"Stop": [other]}, "keep": True}), encoding="utf-8")
                for _ in range(2):
                    result = subprocess.run(
                        [sys.executable, str(SCRIPT), option, str(config)],
                        capture_output=True,
                        encoding="utf-8",
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                value = json.loads(config.read_text(encoding="utf-8"))
                self.assertTrue(value["keep"])
                self.assertEqual(value["hooks"]["Stop"][0], other)
                self.assertEqual(len(value["hooks"]["Stop"]), 2)
                self.assertIn(f"{HOOK_COMMAND} {provider}", value["hooks"]["Stop"][1]["hooks"][0]["command"])
                self.assertEqual(len(list(self.root.glob(f"{provider}.json.next-action-backup-*"))), 1)

    def test_missing_settings_file_is_created(self) -> None:
        config = self.root / "new" / "settings.json"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--install-claude", str(config)],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(json.loads(config.read_text(encoding="utf-8"))["hooks"]["Stop"]), 1)

    def test_broken_config_is_left_untouched(self) -> None:
        config = self.root / "hooks.json"
        config.write_text("{broken", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--install-codex", str(config)],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(config.read_text(encoding="utf-8"), "{broken")

    def test_helper_is_registered_in_settings_so_it_survives_reopening(self) -> None:
        # Skillに付けた登録は、セッションを開き直すと外れる
        skills = sorted((REPO / "claude" / "skills").glob("*/SKILL.md"))
        self.assertTrue(skills)
        for skill in skills:
            self.assertNotIn("\nhooks:", skill.read_text(encoding="utf-8").split("---\n")[1], skill)
        installer = (REPO / "scripts" / "install.sh").read_text(encoding="utf-8")
        self.assertIn('cp "$repo_dir/scripts/next_action.py" "$runtime_dir/next-action"', installer)
        self.assertIn('--install-claude "$HOME/.claude/settings.json"', installer)
        self.assertIn('--install-codex "$HOME/.codex/hooks.json"', installer)


if __name__ == "__main__":
    unittest.main()
