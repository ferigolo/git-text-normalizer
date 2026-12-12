# comment-translator

Translate and format comments and eligible string literals in staged Git changes.
The tool uses Tree-sitter to locate the text and Argos Translate to translate it
locally. The default translates comments to English and leaves strings alone.

Install the package in the consuming project's Python 3.14 environment.
Run `translate-comments-setup --install`, then call `translate-comments` from
the project's pre-commit hook.

## Configure a project

Place `.comment-translator.toml` at the repository root. The hook reads the
working-tree copy so settings take effect immediately.

```toml
[comments]
translate = true
source_language = "auto"
target_language = "en"
auto_sources = ["pt"]
initial_case = "preserve"
punctuation = "preserve"

[strings]
translate = false
source_language = "auto"
target_language = "en"
auto_sources = ["pt"]
initial_case = "preserve"
punctuation = "preserve"
```

- Choose a source language code or use `auto` to detect among `auto_sources`
  and the target language. Text detected as the target language is preserved.
  The default candidate is Portuguese, or English when the target is Portuguese.
  Add other languages used by your project and rerun setup. Setup prefers a
  direct model from the Argos catalog and can route through English when both
  legs are available.
- Set `initial_case` to `upper`, `lower`, or `preserve`. This affects the first
  cased letter of an eligible line or literal. Set `punctuation` to `required`
  to add a terminal period when missing, `none` to remove terminal sentence
  punctuation, or `preserve` to keep the translation's punctuation. Formatting
  also works with `translate = false`.
- Set `strings.translate = true` to translate strings automatically. The
  previous `strings.mode = "automatic"` setting is still accepted. Strings are
  limited to simple, single-line prose literals. The hook skips format
  specifiers, interpolations, obvious technical identifiers, and recognized
  imports and keys. Add `comment-translator: ignore` in a source comment to
  preserve all strings on that line.

```cpp
printf("Não foi possível conectar.\n");
printf("Mensagem exigida pelo teste.\n"); // comment-translator: ignore
```

## Staged changes

The hook processes only lines added or changed in `git diff --cached`. It
preserves other lines even inside a multiline comment. Only recognized text
inside comments or eligible strings can be changed. It does not format
indentation, whitespace outside those spans, or other source code. Makefile
recipes use the Bash grammar. Setup discovers the parsers required by files
tracked in the Git index, including files staged for the first time.

The translation patch updates the Git index and working copy together. If an
affected file has unstaged edits, the hook stops the commit and preserves both
versions. The hook uses the local cache and does not download models or parsers.
