# comment-translator

Translate Portuguese comments to English in staged Git diffs. The hook uses
Tree-sitter to identify comments and Argos Translate for local translation.

Run `uv sync --locked` to install the package and
`uv run --locked translate-comments-setup --install` to prepare the local
parsers and translation model. The consuming repository can call
`translate-comments` from its pre-commit hook.

The initial parsers cover C++ and CMake.
