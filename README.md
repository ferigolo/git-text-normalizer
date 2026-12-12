# git-text-normalizer

Translate and format comments and eligible string literals in staged Git changes.
The tool uses Tree-sitter to locate the text and Argos Translate to translate it
locally. The default translates comments to English and leaves strings alone.

## Install in a project

On a POSIX system with Git and uv 0.13.13 or later, run this from the consuming repository. Replace
the source path with the location of your `git-text-normalizer` checkout.

```sh
uvx --from ../git-text-normalizer git-text-normalizer-init --source ../git-text-normalizer
```

For a published Git tag, use the Git repository as the package source:

```sh
uvx --from 'git+https://github.com/ferigolo/git-text-normalizer.git@v0.1.0' \
  git-text-normalizer-init --git-url https://github.com/ferigolo/git-text-normalizer.git --tag v0.1.0
```

The installer declares the development dependency in
`.git-text-normalizer/pyproject.toml` and prepares an isolated Python 3.14
environment. It creates the lockfile, launcher, and default configuration
when absent. If an existing `.githooks/pyproject.toml` already declares the
package, the installer reuses that environment. It installs the
required parsers and translation models. It preserves existing configuration
and hooks. On Git 2.54 and later it can register its own named pre-commit hook.
With older Git or a project-managed hook pipeline, use `--no-register` and run
`./.git-text-normalizer/git-text-normalizer` from the existing hook.

To add the package to a project that already manages its own environment, declare
it as a dependency there and run `git-text-normalizer-setup --install` from the
repository root. Its pre-commit hook can then call `git-text-normalize` directly.
In `remote-desktop-app`, `make setup` already performs this setup. Run the setup
again when adding a parser or changing translation language pairs.

Setup reports the languages it detected in the Git index, the Tree-sitter
grammars they require, and which grammars are already cached or downloading.
Interactive terminals show colored setup output. Set `NO_COLOR=1` to disable it.

After adding a file in a new language with `git add`, rerun
`git-text-normalizer-setup --install` in the tool environment. The hook uses
cached grammars. If it needs a missing grammar, it stops the commit and
reports it instead of downloading it. If you stage the removal of the last
file in a language, that language drops out of the next setup scan. The
grammar stays cached for reuse, even when another project shares the cache.

Models and parsers default to `argos-packages/` and `parsers/` inside the tool's
environment. Set `ARGOS_PACKAGES_DIR` or `GIT_TEXT_NORMALIZER_PARSER_CACHE` during
both setup and hook execution to use different directories.

## Configure a project

Place `.git-text-normalizer.toml` at the repository root. The hook reads the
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
  imports and keys. Add `git-text-normalizer: ignore` in a source comment to
  preserve all strings on that line.

```cpp
printf("Não foi possível conectar.\n");
printf("Mensagem exigida pelo teste.\n"); // git-text-normalizer: ignore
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
