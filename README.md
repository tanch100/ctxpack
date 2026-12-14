# ctxpack 📦

**Pack a repo into one LLM-ready file that actually fits the context window.**

Tools that dump a whole repo into one prompt are great until the repo is bigger than the model's
context. Then you're left guessing which files to cut. `ctxpack` makes that choice for you:

- 🎯 **`--budget 50k`**: a hard token limit. The most important files go in whole.
- 🔍 **`--focus "auth login"`**: files related to what you're working on rank first.
- ✂️ **Outlines, not omissions**: files that don't fit are cut to their signatures
  (`def`, `class`, `function`, `interface`, `func`, `fn`…) with line numbers, so the model still
  knows they exist and what they expose.
- 🔒 **Secret redaction**: API keys and private keys become `[REDACTED]` before they reach a chatbot.
  `.env` files are never packed.
- 📝 **`--task "..."`** puts your instructions at the top, ready to paste.

Zero dependencies. Pure Python 3.8+. Uses `git ls-files` when available, so `.gitignore` is honoured exactly.

## Example

Flask is ~289k tokens. Ask about sessions with an 8k budget:

```
$ ctxpack flask -b 8k -f "session cookie" -t "Explain how Flask signs session cookies" --stats
mode       tokens   score  path
full        3,739    86.5  src/flask/sessions.py  (focus: path, focus: 40 mentions)
full          196    64.1  tests/test_session_interface.py  (focus: path, focus: 11 mentions)
full          410    49.9  README.md  (key file)
outline    16,945    46.2  src/flask/app.py  (entry point, focus: 35 mentions)
outline     2,534    41.9  src/flask/testing.py  (focus: 25 mentions)
...
```

The file that matters goes in whole, the huge `app.py` goes in as a 50-line outline, and the
other 200+ files take up one line each in a collapsed tree:

```
├── docs/  (79 files omitted)
├── examples/  (42 files omitted)
├── src/
│   └── flask/
│       ├── app.py  (outline)
│       ├── sessions.py
│       ├── testing.py  (outline)
...
```

## Install

```bash
pip install git+https://github.com/tanch100/ctxpack
```

## Usage

```bash
ctxpack                                  # whole repo → stdout
ctxpack -o context.md                    # → file
ctxpack -c                               # → clipboard
ctxpack -b 50k                           # fit in 50,000 tokens
ctxpack -b claude                        # presets: claude, gpt, gemini, small, tiny
ctxpack -f "payment webhook" -b 30k      # rank files about payments first
ctxpack -t "Find the bug in checkout" -f checkout -b 30k -c
ctxpack -i "src/*" -x "*.test.ts"        # include / exclude globs
ctxpack --format xml                     # <file path="..."> tags (good for Claude)
ctxpack --stats -b 20k                   # see what goes in and why, without packing
ctxpack --no-outlines --no-redact --no-git
```

The token count is an estimate (≈ 4 characters per token, no tokenizer needed), and the
`--budget` is enforced against that same estimate. Leave some headroom for the model's answer.

## How files are ranked

| Signal | Effect |
|---|---|
| Focus words in the path | big boost |
| Focus words in the content | boost (diminishing) |
| Root `README`, `CLAUDE.md`, `AGENTS.md`, `package.json`, `pyproject.toml`, `go.mod`… | boost |
| Entry points (`main`, `app`, `index`, `server`, `cli`, `routes`, `models`…) | boost |
| Inside `src/`, `lib/`, `app/`, `pkg/` | small boost |
| Tests, docs, examples, CI config, generated code | penalty |
| Very large files, deep nesting | small penalty |

Then it goes down the ranked list once: whole file if it fits (any single file is capped at 25% of
the budget, unless its path matches your focus), else an outline if that fits, else just the tree entry.

## Works well with

- **Claude / ChatGPT / Gemini web**: `ctxpack -b claude -c`, then paste.
- **Agents**: put `ctxpack --stats` output in a prompt so the agent knows the repo's shape.
- **[vibecheck](https://github.com/tanch100/vibecheck)**: scan your vibe-coded project for leaked
  keys and AI leftovers, then pack the context to fix them.

## Development

```bash
python -m unittest discover -s tests -t . -v
```

## License

MIT
