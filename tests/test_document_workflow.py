from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
RULES = REPO / "AGENTS.md"
ROLE_SKILLS = (
    REPO / "codex" / "skills" / "pm" / "SKILL.md",
    REPO / "codex" / "skills" / "tl" / "SKILL.md",
    REPO / "codex" / "skills" / "implementer" / "SKILL.md",
    REPO / "codex" / "skills" / "auditor" / "SKILL.md",
    REPO / "claude" / "skills" / "auditor" / "SKILL.md",
)


class DocumentWorkflowTest(unittest.TestCase):
    def test_workflow_engine_is_removed_from_new_role_sessions(self) -> None:
        self.assertFalse((REPO / "scripts" / "flowctl.py").exists())
        self.assertFalse((REPO / "scripts" / "flowctl_lib.py").exists())
        self.assertFalse((REPO / "tests" / "test_flowctl.py").exists())
        for skill in ROLE_SKILLS:
            text = skill.read_text(encoding="utf-8")
            self.assertNotIn("flowctl", text, skill)
            self.assertNotIn("role-start", text, skill)

        rules = RULES.read_text(encoding="utf-8")
        self.assertIn("工程ツールやprovider hookは廃止した", rules)
        self.assertIn("SSH、`scp`、`sftp`、`rsync`", rules)

    def test_legacy_hook_cleanup_only_removes_ai_devteam_groups(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "hooks.json"
            config.write_text(
                json.dumps(
                    {
                        "hooks": {
                            "PreToolUse": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "python3 ~/.ai-devteam/bin/flowctl hook --provider codex",
                                        }
                                    ]
                                },
                                {"hooks": [{"type": "command", "command": "./scripts/keep-hook"}]},
                            ],
                            "SessionEnd": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "python3 /tmp/flowctl.py hook --provider claude",
                                        }
                                    ]
                                }
                            ],
                        },
                        "keep": True,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, str(REPO / "scripts" / "remove_legacy_role_hooks.py"), str(config)],
                capture_output=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            cleaned = json.loads(config.read_text(encoding="utf-8"))
            self.assertTrue(cleaned["keep"])
            self.assertEqual(cleaned["hooks"], {"PreToolUse": [{"hooks": [{"type": "command", "command": "./scripts/keep-hook"}]}]})
            self.assertEqual(len(list(config.parent.glob("hooks.json.ai-devteam-retired-backup-*"))), 1)

    def test_compatibility_bridge_never_blocks_an_already_open_session(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(REPO / "scripts" / "retired_flowctl_compat.py"),
                "hook",
                "--provider",
                "codex",
            ],
            input='{"hook_event_name":"PreToolUse"}\n',
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_comment_migration_and_document_ownership_rules_are_preserved(self) -> None:
        rules = RULES.read_text(encoding="utf-8")
        self.assertIn("複数行のJSDoc", rules)
        self.assertIn("コメントの文末には「。」を付けない", rules)
        self.assertIn("migrate dev", rules)
        self.assertIn("隔離・破棄可能な環境", rules)
        self.assertIn("README、ガイド、運用手順、設計書、ADR等の正式文書はPMが更新する", rules)

    def test_role_skills_read_project_rules_and_do_not_replace_formal_sessions(self) -> None:
        rules = RULES.read_text(encoding="utf-8")
        self.assertIn("呼び名が`feature_impl`", rules)
        self.assertIn("正式役割の代行であり禁止", rules)
        self.assertIn("PMは実装、監査、TL判断を目的とするサブエージェントを起動しない", rules)

        expected_rules = {
            "codex/skills/pm/SKILL.md": "`AGENTS.md`を全文確認",
            "codex/skills/tl/SKILL.md": "`AGENTS.md`を全文確認",
            "codex/skills/implementer/SKILL.md": "`AGENTS.md`を全文確認",
            "codex/skills/auditor/SKILL.md": "`AGENTS.md`を全文確認",
            "claude/skills/auditor/SKILL.md": "`CLAUDE.md`を全文確認",
        }
        for relative_path, marker in expected_rules.items():
            skill = (REPO / relative_path).read_text(encoding="utf-8")
            self.assertIn(marker, skill)
            self.assertIn("自動読込みだけを根拠に省略しない", skill)
        scenarios = (REPO / "tests" / "pm-scenarios.md").read_text(encoding="utf-8")
        self.assertIn("PMによる正式役割の子起動", scenarios)

    def test_pm_initial_understanding_and_narrow_followup_are_documented(self) -> None:
        rules = RULES.read_text(encoding="utf-8")
        skill = (REPO / "codex" / "skills" / "pm" / "SKILL.md").read_text(encoding="utf-8")
        delivery = (REPO / "codex" / "skills" / "pm" / "references" / "delivery-gates.md").read_text(
            encoding="utf-8"
        )
        scenarios = (REPO / "tests" / "pm-scenarios.md").read_text(encoding="utf-8")
        for text in (rules, skill):
            self.assertIn("初めて扱う機能・task・既存案件", text)
            self.assertIn("一時診断スクリプト", text)
            self.assertIn("初回把握", text)
        self.assertIn("フルテストはリリース前の定例儀式ではない", delivery)
        self.assertIn("初回キャッチアップ", scenarios)
        self.assertIn("既存CLIのdry-run失敗", scenarios)

    def test_results_always_include_an_immediate_handoff(self) -> None:
        rules = RULES.read_text(encoding="utf-8")
        pm = (REPO / "codex" / "skills" / "pm" / "SKILL.md").read_text(encoding="utf-8")
        implementer = (REPO / "codex" / "skills" / "implementer" / "SKILL.md").read_text(encoding="utf-8")
        scenarios = (REPO / "tests" / "pm-scenarios.md").read_text(encoding="utf-8")

        self.assertIn("即時次アクション", rules)
        self.assertIn("工程の全体計画や将来の順番は", rules)
        self.assertIn("同じ既存実装担当へ渡す", pm)
        self.assertIn("複数文書へ複製してから実装へ渡すことを開始条件にしない", pm)
        self.assertIn("最終応答の末尾に`即時次アクション: 既存PMセッションへ`", implementer)
        for relative_path in ("codex/skills/auditor/SKILL.md", "claude/skills/auditor/SKILL.md"):
            auditor = (REPO / relative_path).read_text(encoding="utf-8")
            self.assertIn("既存PMセッションへそのまま送れる短いコードブロック", auditor)
            self.assertIn("provider hook、工程状態、書式、ファイル名を開始阻害として挙げない", auditor)
            self.assertNotIn("監査結果（基本は", auditor)
        self.assertIn("監査是正の即時handoff", scenarios)
        self.assertIn("監査結果の即時次アクション", scenarios)

    def test_audit_sessions_continue_within_the_same_feature(self) -> None:
        rules = RULES.read_text(encoding="utf-8")
        pm = (REPO / "codex" / "skills" / "pm" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("同じ機能の監査は、別taskも再監査も、前回と同じ", rules)
        self.assertNotIn("監査は監査単位で独立させる", rules)
        self.assertIn("### 監査セッションの選び方", pm)
        self.assertIn("同じ文を貼り付け", pm)
        for relative_path in ("codex/skills/auditor/SKILL.md", "claude/skills/auditor/SKILL.md"):
            auditor = (REPO / relative_path).read_text(encoding="utf-8")
            self.assertIn("前回の結論や記憶を根拠にせず", auditor, relative_path)

    def test_next_action_is_never_optional(self) -> None:
        self.assertIn("最後を必ず`即時次アクション:`の行で終える", RULES.read_text(encoding="utf-8"))
        for skill in ROLE_SKILLS:
            self.assertIn("`即時次アクション: なし（理由）`", skill.read_text(encoding="utf-8"), skill)
        for document in (REPO / "codex" / "skills").rglob("*.md"):
            self.assertNotIn("求めた場合だけ", document.read_text(encoding="utf-8"), document)

    def test_original_request_and_broken_code_checks_are_required(self) -> None:
        skills = REPO / "codex" / "skills"
        rules = RULES.read_text(encoding="utf-8")
        self.assertIn("発言の原文のまま`instruction.md`の冒頭へ残す", rules)
        self.assertIn("対象の挙動を一時的に壊すと失敗する", rules)
        self.assertIn("「オーナーの依頼（原文）」", (skills / "pm" / "SKILL.md").read_text(encoding="utf-8"))
        implementer = (skills / "implementer" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("「オーナーの依頼（原文）」", implementer)
        self.assertIn("どう壊すと失敗したか", implementer)
        loop = (skills / "implementer" / "references" / "implementation-loop.md").read_text(encoding="utf-8")
        self.assertIn("壊した変更の戻し忘れ", loop)
        for relative_path in ("codex/skills/auditor/SKILL.md", "claude/skills/auditor/SKILL.md"):
            auditor = (REPO / relative_path).read_text(encoding="utf-8")
            self.assertIn("「オーナーの依頼（原文）」", auditor, relative_path)
            self.assertIn("対象の挙動を壊しても失敗しないテスト", auditor, relative_path)

    def test_commit_requests_carry_a_japanese_message(self) -> None:
        pm = REPO / "codex" / "skills" / "pm"
        skill = (pm / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("### コミットを頼むとき", skill)
        self.assertIn("前の返答で出したものでも", skill)
        gates = (pm / "references" / "delivery-gates.md").read_text(encoding="utf-8")
        self.assertIn("日本語のコミット文を必ず付ける", gates)

    def test_handoffs_are_short_and_name_their_sender(self) -> None:
        self.assertIn("資料にない内容だけを書き足す", RULES.read_text(encoding="utf-8"))
        for side, sender in (("codex", "Codex監査"), ("claude", "Claude監査")):
            auditor = (REPO / side / "skills" / "auditor" / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(f"{sender}の結果: 修正必要", auditor)
            self.assertNotIn("blocking指摘:", auditor)
        skills = REPO / "codex" / "skills"
        self.assertIn("PMからの監査依頼: [機能名/task]", (skills / "pm" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("実装担当の提出: [機能名/task]", (skills / "implementer" / "SKILL.md").read_text(encoding="utf-8"))

    def test_distributed_rules_are_product_neutral(self) -> None:
        documents = [RULES, REPO / "README.md"]
        documents.extend((REPO / "codex" / "skills").rglob("*.md"))
        documents.extend((REPO / "claude" / "skills").rglob("*.md"))
        current_project_markers = (
            "h" + "anamii",
            "project-" + "lifecycle",
            "task" + "-10",
            "c" + "addy",
            "xml" + "rpc",
            "app" + "run",
            "sa" + "kura",
            "front" + "end",
            "build" + "er",
        )
        for document in documents:
            text = document.read_text(encoding="utf-8").lower()
            for marker in current_project_markers:
                self.assertNotIn(marker, text, document)

    def test_markdown_quote_blocks_are_not_used_for_handoffs(self) -> None:
        documents = [RULES, REPO / "README.md"]
        documents.extend((REPO / "codex" / "skills").rglob("*.md"))
        documents.extend((REPO / "claude" / "skills").rglob("*.md"))
        quote_marker = chr(62)

        self.assertIn("Markdownの引用ブロック", RULES.read_text(encoding="utf-8"))
        for document in documents:
            for line in document.read_text(encoding="utf-8").splitlines():
                self.assertFalse(line.lstrip().startswith(quote_marker), f"Markdown quote in {document}: {line}")


if __name__ == "__main__":
    unittest.main()
