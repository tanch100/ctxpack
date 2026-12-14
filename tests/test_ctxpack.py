import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from ctxpack.cli import main, parse_budget
from ctxpack.core import (build_tree, estimate_tokens, fence_for, make_outline, matches, pack,
                          redact)


def make_repo(files, git=False):
    d = tempfile.mkdtemp()
    for rel, content in files.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        with open(p, mode) as fh:
            fh.write(content)
    if git:
        subprocess.run(["git", "init", "-q", d], check=True)
    return d


SAMPLE = {
    "README.md": "# Demo\n\nA demo app.\n",
    "package.json": '{"name": "demo"}',
    "src/auth/login.ts": "export function login(user: string) {\n  return checkPassword(user);\n}\n",
    "src/auth/session.ts": "export const session = () => 'auth token';\n",
    "src/billing/invoice.ts": "export function invoice() {\n" + "  // pad\n" * 400 + "}\n",
    "src/utils.ts": "export const add = (a: number, b: number) => a + b;\n",
    "tests/login.test.ts": "import { login } from '../src/auth/login';\n",
    "logo.png": b"\x89PNG\x00\x00\x00",
    "package-lock.json": '{"lockfileVersion": 3}',
    ".env": "SECRET=1",
    "node_modules/x/index.js": "module.exports = 1;",
}


class Core(unittest.TestCase):
    def test_full_pack_includes_text_skips_junk(self):
        doc, ranked, meta = pack(make_repo(SAMPLE), use_git=False)
        paths = {e.path for e in ranked}
        self.assertIn("src/auth/login.ts", paths)
        for junk in ("logo.png", "package-lock.json", ".env", "node_modules/x/index.js"):
            self.assertNotIn(junk, paths)
        self.assertIn("### src/auth/login.ts", doc)
        self.assertIn("```typescript", doc)
        self.assertEqual(meta["omitted"], 0)

    def test_budget_is_a_hard_limit(self):
        repo = make_repo(SAMPLE)
        for budget in (150, 300, 600, 1000, 5000):
            with self.subTest(budget=budget):
                doc, _, meta = pack(repo, budget=budget, use_git=False)
                self.assertLessEqual(estimate_tokens(doc), budget)

    def test_focus_ranks_related_files_first(self):
        _, ranked, _ = pack(make_repo(SAMPLE), focus="auth login", use_git=False)
        top = [e.path for e in ranked[:2]]
        self.assertIn("src/auth/login.ts", top)
        self.assertNotIn("src/billing/invoice.ts", top)

    def test_big_file_becomes_outline(self):
        _, ranked, _ = pack(make_repo(SAMPLE), budget=600, use_git=False)
        invoice = next(e for e in ranked if e.path == "src/billing/invoice.ts")
        self.assertEqual(invoice.mode, "outline")
        self.assertIn("export function invoice()", invoice.outline)

    def test_no_outlines_flag(self):
        _, ranked, _ = pack(make_repo(SAMPLE), budget=600, outlines=False, use_git=False)
        self.assertFalse(any(e.mode == "outline" for e in ranked))

    def test_gitignore_respected_without_git(self):
        repo = make_repo(dict(SAMPLE, **{".gitignore": "src/billing/\n*.log\n", "debug.log": "x"}))
        _, ranked, _ = pack(repo, use_git=False)
        paths = {e.path for e in ranked}
        self.assertNotIn("src/billing/invoice.ts", paths)
        self.assertNotIn("debug.log", paths)

    def test_git_mode(self):
        repo = make_repo(dict(SAMPLE, **{".gitignore": "src/billing/\n"}), git=True)
        _, ranked, meta = pack(repo)
        self.assertEqual(meta["source"], "git")
        self.assertNotIn("src/billing/invoice.ts", {e.path for e in ranked})
        self.assertIn("src/auth/login.ts", {e.path for e in ranked})

    def test_include_exclude(self):
        repo = make_repo(SAMPLE)
        _, ranked, _ = pack(repo, include=["src/*"], exclude=["src/billing/*"], use_git=False)
        self.assertEqual({e.path for e in ranked},
                         {"src/auth/login.ts", "src/auth/session.ts", "src/utils.ts"})

    def test_secrets_redacted(self):
        key = "sk-ant-api03-" + "x" * 30
        doc, _, meta = pack(make_repo({"config.py": f'KEY = "{key}"\n'}), use_git=False)
        self.assertNotIn(key, doc)
        self.assertIn("[REDACTED]", doc)
        self.assertEqual(meta["redactions"], 1)
        doc, _, _ = pack(make_repo({"config.py": f'KEY = "{key}"\n'}), use_git=False, redact_secrets=False)
        self.assertIn(key, doc)

    def test_private_key_block_redacted(self):
        marker = "RSA PRIVATE " + "KEY"  # split so scanners don't flag this test
        text, n = redact(f"a\n-----BEGIN {marker}-----\nMIIabc\n-----END {marker}-----\nb")
        self.assertEqual(n, 1)
        self.assertNotIn("MIIabc", text)

    def test_xml_format(self):
        doc, _, _ = pack(make_repo(SAMPLE), fmt="xml", use_git=False, instructions="Fix <bug>")
        self.assertTrue(doc.startswith("<repository"))
        self.assertIn('<file path="src/auth/login.ts" mode="full">', doc)
        self.assertIn("Fix &lt;bug&gt;", doc)

    def test_instructions_on_top(self):
        doc, _, _ = pack(make_repo(SAMPLE), use_git=False, instructions="Fix the login bug")
        self.assertLess(doc.index("Fix the login bug"), doc.index("## File tree"))

    def test_empty_repo(self):
        _, ranked, meta = pack(make_repo({}), use_git=False)
        self.assertEqual(ranked, [])


class Helpers(unittest.TestCase):
    def test_fence_grows_when_content_has_backticks(self):
        self.assertEqual(fence_for("plain"), "```")
        self.assertEqual(fence_for("```js\nx\n```"), "````")

    def test_outline_python_ignores_comments(self):
        src = "# just a comment\nimport os\n\nclass A:\n    def run(self):\n        x = 1\n"
        ol = make_outline(src, "a.py")
        self.assertIn("class A:", ol)
        self.assertIn("def run", ol)
        self.assertNotIn("comment", ol)
        self.assertNotIn("x = 1", ol)

    def test_outline_markdown_headings(self):
        self.assertIn("## Setup", make_outline("# T\ntext\n## Setup\nmore", "README.md"))

    def test_outline_go_rust(self):
        self.assertIn("func main()", make_outline("package main\nfunc main() {\n}\n", "m.go"))
        self.assertIn("pub fn run", make_outline("pub fn run() {}\nlet x = 1;", "l.rs"))

    def test_tree_collapses_omitted_dirs(self):
        tree = build_tree([("a/x.py", "omitted"), ("a/y.py", "omitted"), ("b/z.py", "full"),
                           ("b/w.py", "outline")])
        self.assertIn("a/  (2 files omitted)", tree)
        self.assertIn("z.py", tree)
        self.assertIn("w.py  (outline)", tree)

    def test_gitignore_matching(self):
        self.assertTrue(matches("build/out.js", ["build"]))
        self.assertTrue(matches("pkg/dist/a.js", ["dist"]))
        self.assertTrue(matches("x.log", ["*.log"]))
        self.assertTrue(matches("src/gen/a.ts", ["src/gen"]))
        self.assertFalse(matches("src/general.ts", ["src/gen"]))

    def test_parse_budget(self):
        self.assertEqual(parse_budget("50k"), 50_000)
        self.assertEqual(parse_budget("1.5m"), 1_500_000)
        self.assertEqual(parse_budget("12000"), 12_000)
        self.assertEqual(parse_budget("claude"), 180_000)


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_stdout_and_summary(self):
        code, out, err = self.run_cli(make_repo(SAMPLE), "--no-git")
        self.assertEqual(code, 0)
        self.assertIn("# ", out)
        self.assertIn("ctxpack:", err)

    def test_output_file_not_repacked(self):
        repo = make_repo(SAMPLE)
        target = os.path.join(repo, "context.md")
        self.run_cli(repo, "--no-git", "-o", target)
        self.run_cli(repo, "--no-git", "-o", target)
        with open(target) as fh:
            self.assertNotIn("### context.md", fh.read())

    def test_stats(self):
        code, out, _ = self.run_cli(make_repo(SAMPLE), "--no-git", "--stats", "-f", "login")
        self.assertIn("src/auth/login.ts", out.splitlines()[1])

    def test_errors(self):
        self.assertEqual(self.run_cli("/no/such/dir")[0], 2)
        self.assertEqual(self.run_cli(make_repo({}), "--no-git")[0], 1)
        with self.assertRaises(SystemExit):
            self.run_cli(".", "--budget", "lots")


if __name__ == "__main__":
    unittest.main()
