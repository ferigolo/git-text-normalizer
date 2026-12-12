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
Rerun setup when changing translation language pairs.

Setup reports the languages it detected in the Git index, the Tree-sitter
grammars they require, and which grammars are already cached or downloading.
Interactive terminals show colored setup output. Set `NO_COLOR=1` to disable it.

When a staged file needs a grammar, the hook uses the cache or downloads the
missing grammar automatically. The commit continues once the grammar is
available. If the download fails, the hook reports the grammar and leaves
the staged files intact. Stage the removal of the last file in a language
for it to drop out of the next setup scan. Its grammar stays cached for
reuse, even when another project shares the cache.

Models and parsers default to `argos-packages/` and `parsers/` inside the tool's
environment. Set `ARGOS_PACKAGES_DIR` or `GIT_TEXT_NORMALIZER_PARSER_CACHE` during
both setup and hook execution to use different directories.

## Disable or uninstall the hook

Run these commands from the consuming repository using the installed tool
environment. If the executable is already on your PATH, use
`git-text-normalizer-init` directly.

```sh
.git-text-normalizer/.venv/bin/git-text-normalizer-init --disable
.git-text-normalizer/.venv/bin/git-text-normalizer-init --enable
.git-text-normalizer/.venv/bin/git-text-normalizer-init --uninstall
.git-text-normalizer/.venv/bin/git-text-normalizer-init --uninstall --keep-config
```

Disabling preserves the installation and settings. Use `--enable` to
re-enable the hook. Uninstalling unregisters the managed hook and
removes its launchers, legacy scripts, and dedicated local environments,
including their grammar and model downloads. `--keep-config` preserves
`.git-text-normalizer.toml` and any legacy `.comment-translator.toml`.

Shared caches outside the tool environment are preserved. In a shared hook
environment, uninstall removes the tool dependency and preserves the other
dependencies. If a custom hook calls the normalizer, uninstall preserves the
custom script and reports that its call needs to be removed.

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
wrap_column = 100
multiline_style = "preserve"

[strings]
translate = false
source_language = "auto"
target_language = "en"
auto_sources = ["pt"]
initial_case = "preserve"
punctuation = "preserve"
# wrap_column = 100
```

- Choose a source language code or use `auto` to detect among `auto_sources`
  and the target language. Text detected as the target language is preserved.
  The default candidate is Portuguese, or English when the target is Portuguese.
  Add other languages used by your project and rerun setup. Setup prefers a
  direct model from the Argos catalog and can route through English when both
  legs are available.
- Set `initial_case` to `upper`, `lower`, or `preserve`. This affects the first
  cased letter of the logical comment or string. Set `punctuation` to `required`
  to add terminal punctuation when missing, `none` to remove it, or `preserve`
  to keep the translation's punctuation. Case and punctuation are applied
  before wrapping, without adding punctuation to continuation lines.
  Formatting also works with `translate = false`.
- Set `strings.translate = true` to translate strings automatically. The
  previous `strings.mode = "automatic"` setting is still accepted. Strings are
  limited to plain prose literals and supported adjacent literals. The hook skips format
  specifiers, interpolations, obvious technical identifiers, and recognized
  imports and keys. Add `git-text-normalizer: ignore` in a source comment to
  preserve all strings on that line.

```cpp
printf("Não foi possível conectar.\n");
printf("Mensagem exigida pelo teste.\n"); // git-text-normalizer: ignore
```

## Multiline formatting

Set `wrap_column` in either section to control the target line length,
including indentation and comment or quote markers. The default is `100`
for comments and for strings when `strings.translate = true`. String
wrapping starts disabled otherwise. Use `0` to turn wrapping off or an
integer of at least `20` to set it explicitly. Long words stay intact.

Comments default to `multiline_style = "preserve"`. Use `"block"` to combine
adjacent, standalone `//` prose comments as `/* … */` in languages that
support that block syntax. Ordinary existing block comments can also
reflow, keeping paragraph breaks. Directives, marked code and documentation
comment delimiters are preserved.

C, C++, and Python can wrap plain strings as adjacent literals. Python
uses parentheses where needed. This layout preserves the literal's value,
including spaces and existing edge escapes. Interpolated strings, format
specifiers, and strings in other grammars retain their existing layout.

Reflow requires all original lines of the unit to be staged. For a partially
staged comment, text changes only on staged lines. Initial case applies on
the first prose line and punctuation on the last, only when those lines
are staged. Partially staged multiline literals keep their existing layout
and content.

## Staged changes

The hook processes only lines added or changed in `git diff --cached`. It
preserves other lines even inside a multiline comment. Only recognized text
inside comments or eligible strings can be changed. It does not format
indentation, whitespace outside those spans, or other source code. Makefile
recipes use the Bash grammar. Setup discovers the parsers required by files
tracked in the Git index, including files staged for the first time.

The translation patch updates the Git index and working copy together. If an
affected file has unstaged edits, the hook stops the commit and preserves both
versions. A commit can use the network to fetch a missing grammar. Translation
models are prepared during setup.
