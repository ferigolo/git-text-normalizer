# comment-translator

Translate Portuguese comments to English in staged Git diffs. The hook uses
Tree-sitter to identify comments and Argos Translate for local translation.

Run `uv sync --locked` to install the package and
`uv run --locked translate-comments-setup --install` to prepare the local
parsers and translation model. The consuming repository can call
`translate-comments` from its pre-commit hook.

Setup detects languages from the Git index and prepares their parsers.
The detection uses filenames and shebangs. The hook uses the local cache.

## Translate strings

Add this opt-in configuration to `.comment-translator.toml`:

```toml
[strings]
mode = "automatic"
```

Use `comment-translator: ignore` in a same-line source comment to preserve all
strings on that line.

Makefile recipe strings use the Bash grammar.
