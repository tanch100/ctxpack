"""Collect, rank and pack a repository into one LLM-ready document."""
import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next",
    ".nuxt", ".svelte-kit", "out", "coverage", ".tox", ".mypy_cache", ".pytest_cache", "target",
    "vendor", ".idea", ".vscode", ".turbo", ".cache", ".gradle", "Pods", ".terraform",
}
SKIP_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "uv.lock",
    "composer.lock", "Gemfile.lock", "go.sum", ".DS_Store", "bun.lockb", "Pipfile.lock",
}
SKIP_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tar", ".mp4",
    ".mp3", ".wav", ".woff", ".woff2", ".ttf", ".eot", ".otf", ".so", ".dylib", ".dll", ".exe",
    ".bin", ".pyc", ".class", ".jar", ".min.js", ".min.css", ".map", ".svg", ".lock", ".sqlite",
    ".db", ".parquet", ".pkl", ".pt", ".onnx", ".h5",
}
LANG = {
    ".py": "python", ".js": "javascript", ".jsx": "jsx", ".ts": "typescript", ".tsx": "tsx",
    ".mjs": "javascript", ".cjs": "javascript", ".go": "go", ".rs": "rust", ".rb": "ruby",
    ".java": "java", ".kt": "kotlin", ".swift": "swift", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".hpp": "cpp", ".cs": "csharp", ".php": "php", ".sh": "bash", ".bash": "bash", ".zsh": "bash",
    ".html": "html", ".css": "css", ".scss": "scss", ".vue": "vue", ".svelte": "svelte",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".md": "markdown",
    ".sql": "sql", ".graphql": "graphql", ".proto": "protobuf", ".tf": "hcl", ".lua": "lua",
    ".dart": "dart", ".ex": "elixir", ".exs": "elixir", ".r": "r", ".scala": "scala",
    ".xml": "xml", ".ini": "ini", ".dockerfile": "dockerfile",
}
MAX_FILE_BYTES = 512_000

SECRET_PATTERNS = [
    re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bsk-(proj-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    re.compile(r"\b(sk|rk)_live_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]

# Lines worth keeping when a file is reduced to an outline.
OUTLINE = re.compile(
    r"^\s*(?:"
    r"(?:async\s+)?def\s|class\s|@\w"                                  # python
    r"|(?:export\s+)?(?:default\s+)?(?:async\s+)?function\b"           # js/ts
    r"|(?:export\s+)?(?:abstract\s+)?class\s|(?:export\s+)?interface\s|(?:export\s+)?type\s+\w+\s*="
    r"|(?:export\s+)?(?:const|let)\s+\w+\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>"
    r"|export\s+(?:const|let|enum)\s"
    r"|func\s|type\s+\w+\s+(?:struct|interface)"                       # go
    r"|(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s|(?:pub\s+)?(?:struct|enum|trait|impl)\b"  # rust
    r"|(?:public|private|protected|internal)\s[^=;]*\("                # java/c#/kotlin
    r")"
)
OUTLINE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
               ".cs", ".swift", ".php", ".rb", ".scala", ".dart", ".vue", ".svelte"}
MD_HEADING = re.compile(r"^#{1,6}\s+\S")


def estimate_tokens(text):
    """~4 characters per token: close enough for budgeting, no dependencies."""
    return (len(text) + 3) // 4


@dataclass
class FileEntry:
    path: str
    text: str
    tokens: int
    score: float = 0.0
    mode: str = "omitted"  # full | outline | omitted
    outline: str = ""
    reasons: list = field(default_factory=list)


def git_files(root):
    """Files git would commit (tracked + untracked, minus ignored). None if not a git repo."""
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    files = [p for p in out.decode("utf-8", "replace").split("\0") if p]
    return [p for p in files if os.path.isfile(os.path.join(root, p))]


def read_gitignore(root):
    pats = []
    p = os.path.join(root, ".gitignore")
    if os.path.isfile(p):
        with open(p, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith(("#", "!")):
                    pats.append(line.strip("/"))
    return pats


def matches(rel, patterns):
    """Minimal .gitignore matching: globs on the full path, the file name, or any folder."""
    name = os.path.basename(rel)
    parts = rel.split("/")
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p):
            return True
        if "/" in p:
            if rel.startswith(p + "/"):
                return True
        elif any(fnmatch.fnmatch(part, p) for part in parts[:-1]):
            return True
    return False


def walk_files(root):
    ignore = read_gitignore(root)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and not matches(rel_dir + d, ignore))
        for fn in sorted(filenames):
            rel = rel_dir + fn
            if not matches(rel, ignore):
                found.append(rel)
    return found


def is_skipped(rel):
    name = os.path.basename(rel).lower()
    if name in {f.lower() for f in SKIP_FILES}:
        return True
    if any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
        return True
    if name.startswith(".env") and not name.endswith((".example", ".sample", ".template")):
        return True  # never pack env files
    return any(name.endswith(ext) for ext in SKIP_EXT)


def read_text(path):
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def redact(text):
    count = 0
    for pat in SECRET_PATTERNS:
        text, n = pat.subn("[REDACTED]", text)
        count += n
    return text, count


def make_outline(text, path=""):
    """Keep only signature lines (or headings for Markdown), with their line numbers."""
    ext = os.path.splitext(path.lower())[1]
    if ext in (".md", ".mdx", ".markdown"):
        pattern = MD_HEADING
    elif ext in OUTLINE_EXT or not path:
        pattern = OUTLINE
    else:
        return ""
    lines = text.splitlines()
    keep = [f"{i:>5}| {l.rstrip()}" for i, l in enumerate(lines, 1) if pattern.match(l)]
    if not keep:
        return ""
    return "\n".join(keep)


IMPORTANT_NAMES = {
    "readme.md": 40, "readme": 40, "readme.rst": 40, "claude.md": 45, "agents.md": 45,
    ".cursorrules": 35, "package.json": 30, "pyproject.toml": 30, "cargo.toml": 30, "go.mod": 30,
    "requirements.txt": 20, "dockerfile": 15, "docker-compose.yml": 15, "makefile": 15,
    "setup.py": 15, "tsconfig.json": 10, "schema.prisma": 25, "openapi.yaml": 20,
}
ENTRY_STEMS = {"main", "app", "index", "server", "cli", "__main__", "api", "routes", "models",
               "schema", "config", "settings", "lib", "core", "handler", "router"}


def tokenize_focus(focus):
    return [w for w in re.split(r"[^a-z0-9_]+", (focus or "").lower()) if len(w) >= 2]


def score_file(entry, focus_words):
    rel = entry.path.lower()
    name = os.path.basename(rel)
    stem = os.path.splitext(name)[0]
    depth = rel.count("/")
    score = 10.0 - min(depth, 6)
    reasons = []
    if name in IMPORTANT_NAMES:
        score += IMPORTANT_NAMES[name] * (1.0 if depth == 0 else 0.25)
        reasons.append("key file" if depth == 0 else "nested key file")
    if stem in ENTRY_STEMS:
        score += 8
        reasons.append("entry point")
    if re.search(r"(^|/)(src|lib|app|pkg|internal|cmd)/", rel):
        score += 4
    if re.search(r"(^|/)(tests?|__tests__|spec)/|\.(test|spec)\.|(^|/)test_", rel):
        score -= 14
    if re.search(r"(^|/)(docs?|examples?|fixtures?|migrations|benchmarks?|scripts)/", rel):
        score -= 10
    if rel.startswith((".github/", ".gitlab/", ".circleci/")):
        score -= 8
    if re.search(r"(generated|\.d\.ts$|_pb2\.py$|\.pb\.go$)", rel):
        score -= 15
    if os.path.splitext(name)[1] in {".json", ".yaml", ".yml", ".csv", ".txt"} and name not in IMPORTANT_NAMES:
        score -= 3
    score -= min(entry.tokens / 4000.0, 8)  # very large files cost more of the budget
    if focus_words:
        text = entry.text.lower()
        path_hits = sum(1 for w in focus_words if w in rel)
        body_hits = sum(min(text.count(w), 20) for w in focus_words)
        if path_hits:
            score += 45 * path_hits
            reasons.append("focus: path")
        if body_hits:
            score += 4 * min(body_hits, 15) ** 0.75
            reasons.append(f"focus: {body_hits} mentions")
    entry.score = round(score, 2)
    entry.reasons = reasons
    return entry.score


def collect(root, include=(), exclude=(), use_git=True, redact_secrets=True):
    root = os.path.abspath(root)
    rels = git_files(root) if use_git else None
    source = "git" if rels is not None else "walk"
    if rels is None:
        rels = walk_files(root)
    entries, redactions, skipped = [], 0, 0
    for rel in sorted(rels):
        rel = rel.replace(os.sep, "/")
        if is_skipped(rel):
            skipped += 1
            continue
        if include and not any(fnmatch.fnmatch(rel, p) for p in include):
            continue
        if exclude and any(fnmatch.fnmatch(rel, p) for p in exclude):
            continue
        text = read_text(os.path.join(root, rel))
        if text is None or not text.strip():
            skipped += 1
            continue
        if redact_secrets:
            text, n = redact(text)
            redactions += n
        entries.append(FileEntry(rel, text, estimate_tokens(text)))
    return entries, {"source": source, "redactions": redactions, "skipped": skipped}


def plan(entries, budget=None, focus=None, outlines=True, overhead_per_file=12, tree_cost=None):
    """Decide which files go in full, which as outlines, and which are left out.

    Greedy by score: the best files go in full while they fit, then the rest get an
    outline if that fits, else they're listed in the tree only.
    """
    words = tokenize_focus(focus)
    for e in entries:
        score_file(e, words)
        e.mode, e.outline = "omitted", ""
    ranked = sorted(entries, key=lambda e: (-e.score, e.path))
    if budget is None:
        for e in ranked:
            e.mode = "full"
        return ranked
    if tree_cost is None:
        tree_cost = sum(len(e.path) // 4 + 4 for e in entries) + 150
    remaining = budget - tree_cost
    # One pass in rank order: full if it fits, else an outline if that fits.
    big = budget * 0.25  # no single file may eat more than a quarter of the budget
    for e in ranked:
        cost = e.tokens + overhead_per_file
        exempt = "focus: path" in e.reasons  # the files you asked about stay whole when they fit
        if cost <= remaining and (e.tokens <= big or exempt or not outlines
                                  or not make_outline(e.text, e.path)):
            e.mode = "full"
            remaining -= cost
            continue
        if outlines:
            ol = make_outline(e.text, e.path)
            ol_cost = estimate_tokens(ol) + overhead_per_file
            if ol and ol_cost <= remaining:
                e.mode, e.outline = "outline", ol
                remaining -= ol_cost
    return ranked


def build_tree(paths_modes):
    """Render a tree. Outlined files are marked; folders whose files were all left out
    collapse to one line so the tree stays cheap on big repos."""
    tree = {}
    for path, mode in paths_modes:
        node = tree
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part + "/", {})
        node[parts[-1]] = mode

    def stats(node):
        total = kept = 0
        for child in node.values():
            if isinstance(child, dict):
                t, k = stats(child)
                total, kept = total + t, kept + k
            else:
                total += 1
                kept += child != "omitted"
        return total, kept

    lines = []

    def walk(node, prefix):
        items = sorted(node.items(), key=lambda kv: (not isinstance(kv[1], dict), kv[0].lower()))
        for i, (name, child) in enumerate(items):
            last = i == len(items) - 1
            branch = "└── " if last else "├── "
            if isinstance(child, dict):
                total, kept = stats(child)
                if kept == 0:
                    lines.append(f"{prefix}{branch}{name}  ({total} file{'s' if total != 1 else ''} omitted)")
                else:
                    lines.append(prefix + branch + name)
                    walk(child, prefix + ("    " if last else "│   "))
            else:
                mark = {"full": "", "outline": "  (outline)", "omitted": "  (omitted)"}[child]
                lines.append(prefix + branch + name + mark)

    walk(tree, "")
    return "\n".join(lines)


def fence_for(text):
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    return "`" * max(3, longest + 1)


def render(root, ranked, meta, budget=None, focus=None, fmt="markdown", instructions=None):
    name = os.path.basename(os.path.abspath(root)) or root
    by_path = sorted(ranked, key=lambda e: e.path)
    full = [e for e in ranked if e.mode == "full"]
    outl = [e for e in ranked if e.mode == "outline"]
    omitted = [e for e in ranked if e.mode == "omitted"]
    tree = build_tree([(e.path, e.mode) for e in by_path])
    # order the body by path so related files sit together
    body_entries = sorted(full + outl, key=lambda e: e.path)

    if fmt == "xml":
        out = [f'<repository name="{xml_escape(name)}">']
        if instructions:
            out.append(f"<instructions>\n{xml_escape(instructions)}\n</instructions>")
        out.append(f"<summary files=\"{len(ranked)}\" full=\"{len(full)}\" outline=\"{len(outl)}\" "
                   f"omitted=\"{len(omitted)}\"" + (f' focus="{xml_escape(focus)}"' if focus else "") + "/>")
        out.append(f"<tree>\n{xml_escape(tree)}\n</tree>")
        for e in body_entries:
            content = e.text if e.mode == "full" else e.outline
            out.append(f'<file path="{xml_escape(e.path)}" mode="{e.mode}">\n{content}\n</file>')
        out.append("</repository>")
        doc = "\n".join(out)
    else:
        out = [f"# {name}", ""]
        if instructions:
            out += ["## Instructions", "", instructions.strip(), ""]
        stats = f"{len(full)} files in full"
        if outl:
            stats += f", {len(outl)} as outlines (signatures only)"
        if omitted:
            stats += f", {len(omitted)} omitted"
        out.append(f"> Packed by ctxpack: {stats}."
                   + (f" Focus: \"{focus}\"." if focus else "")
                   + (f" Budget: {budget:,} tokens." if budget else ""))
        if meta.get("redactions"):
            out.append(f"> {meta['redactions']} secret(s) were replaced with [REDACTED].")
        out += ["", "## File tree", "", "```", tree, "```", ""]
        out += ["## Files", ""]
        for e in body_entries:
            content = e.text if e.mode == "full" else e.outline
            lang = LANG.get(os.path.splitext(e.path)[1].lower(), "")
            if os.path.basename(e.path).lower() == "dockerfile":
                lang = "dockerfile"
            fence = fence_for(content)
            title = f"### {e.path}" + ("  (outline: line numbers + signatures)" if e.mode == "outline" else "")
            out += [title, "", f"{fence}{'' if e.mode == 'outline' else lang}", content.rstrip("\n"), fence, ""]
        doc = "\n".join(out)
    return doc


def xml_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def pack(root, budget=None, focus=None, include=(), exclude=(), fmt="markdown",
         outlines=True, use_git=True, redact_secrets=True, instructions=None):
    entries, meta = collect(root, include, exclude, use_git, redact_secrets)
    ranked = plan(entries, budget, focus, outlines)
    doc = render(root, ranked, meta, budget, focus, fmt, instructions)
    if budget is not None:
        # Re-plan with the overhead (header + tree) we actually measured, so tight budgets
        # aren't left half-empty by a cautious first guess.
        best = (doc, [(e.mode, e.outline) for e in ranked])
        for _ in range(3):
            content = sum(estimate_tokens(e.text if e.mode == "full" else e.outline) + 12
                          for e in ranked if e.mode != "omitted")
            overhead = estimate_tokens(doc) - content
            ranked = plan(entries, budget, focus, outlines, tree_cost=int(overhead * 1.05) + 20)
            doc = render(root, ranked, meta, budget, focus, fmt, instructions)
            if estimate_tokens(doc) > budget:
                break
            if estimate_tokens(doc) > estimate_tokens(best[0]):
                best = (doc, [(e.mode, e.outline) for e in ranked])
        doc = best[0]
        for e, (mode, outline) in zip(ranked, best[1]):
            e.mode, e.outline = mode, outline
    # The plan uses estimates; make the budget a hard limit by dropping the weakest files.
    while budget is not None and estimate_tokens(doc) > budget:
        kept = [e for e in ranked if e.mode != "omitted"]
        if not kept:
            break
        weakest = min(kept, key=lambda e: (e.mode == "full", e.score))
        weakest.mode = "omitted"
        doc = render(root, ranked, meta, budget, focus, fmt, instructions)
    meta.update({
        "files": len(ranked),
        "full": sum(e.mode == "full" for e in ranked),
        "outline": sum(e.mode == "outline" for e in ranked),
        "omitted": sum(e.mode == "omitted" for e in ranked),
        "tokens": estimate_tokens(doc),
        "repo_tokens": sum(e.tokens for e in ranked),
    })
    return doc, ranked, meta
