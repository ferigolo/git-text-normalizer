import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_NAME = ".git-text-normalizer.toml"
LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(?:[-_][a-zA-Z0-9]+)*")
PUNCTUATION = ".!?…。！？"


@dataclass(frozen=True)
class Languages:
    source: str
    target: str
    auto_sources: tuple[str, ...] = ()

    def model_pairs(self):
        sources = self.auto_sources if self.source == "auto" else (self.source,)
        return {(source, self.target) for source in sources if source != self.target}


@dataclass(frozen=True)
class TextPolicy:
    translate: bool
    languages: Languages
    initial_case: str
    punctuation: str
    wrap_column: int = 0
    multiline_style: str = "preserve"

    @property
    def active(self):
        return self.translate or self.has_style

    @property
    def has_style(self):
        return (
            self.initial_case != "preserve"
            or self.punctuation != "preserve"
            or self.wrap_column != 0
            or self.multiline_style != "preserve"
        )

    def format(self, text, *, initial=True, terminal=True):
        if initial and self.initial_case != "preserve":
            for index, char in enumerate(text):
                if char.lower() != char.upper():
                    first = (
                        char.upper() if self.initial_case == "upper" else char.lower()
                    )
                    text = text[:index] + first + text[index + 1 :]
                    break

        if not terminal or self.punctuation == "preserve":
            return text
        content = text.rstrip()
        trailing = text[len(content) :]
        if self.punctuation == "none":
            content = content.rstrip(PUNCTUATION)
        elif content and content[-1] not in PUNCTUATION:
            content += "。" if self.languages.target in {"ja", "zh", "zt"} else "."
        return content + trailing


def read_config(repo: Path):
    for name in (CONFIG_NAME, ".comment-translator.toml"):
        try:
            with (repo / name).open("rb") as stream:
                raw = tomllib.load(stream)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{name}: {error}") from error
        return read_policy(raw, "comments"), read_policy(raw, "strings")

    return read_policy({}, "comments"), read_policy({}, "strings")


def read_policy(raw, section):
    def invalid(field, expected):
        return RuntimeError(f"{CONFIG_NAME}: {section}.{field} must be {expected}")

    options = raw.get(section, {})
    if not isinstance(options, dict):
        raise RuntimeError(f"{CONFIG_NAME}: [{section}] must be a TOML table")

    allowed = {
        "translate",
        "source_language",
        "target_language",
        "auto_sources",
        "initial_case",
        "punctuation",
        "wrap_column",
    }
    if section == "strings":
        allowed.add("mode")
    else:
        allowed.add("multiline_style")
    unknown = options.keys() - allowed
    if unknown:
        raise RuntimeError(
            f"{CONFIG_NAME}: unknown [{section}] option {min(unknown)!r}"
        )

    mode = options.get("mode", "off")
    if mode not in ("off", "automatic"):
        raise invalid("mode", "'off' or 'automatic'")
    enabled = options.get("translate", section == "comments" or mode == "automatic")
    if not isinstance(enabled, bool):
        raise invalid("translate", "true or false")

    source = options.get("source_language", "auto")
    target = options.get("target_language", "en")
    if not isinstance(source, str) or (
        source != "auto" and not LANGUAGE_CODE.fullmatch(source)
    ):
        raise invalid("source_language", "'auto' or an Argos language code")
    if (
        not isinstance(target, str)
        or target == "auto"
        or not LANGUAGE_CODE.fullmatch(target)
    ):
        raise invalid("target_language", "an Argos language code")

    candidates = options.get("auto_sources", ["en" if target == "pt" else "pt"])
    if (
        not isinstance(candidates, list)
        or not candidates
        or not all(
            isinstance(code, str) and code != "auto" and LANGUAGE_CODE.fullmatch(code)
            for code in candidates
        )
    ):
        raise invalid("auto_sources", "a non-empty list of language codes")
    languages = Languages(
        source, target, tuple(sorted(set(candidates))) if source == "auto" else ()
    )

    initial = options.get("initial_case", "preserve")
    if initial not in ("preserve", "upper", "lower"):
        raise invalid("initial_case", "'preserve', 'upper', or 'lower'")
    punctuation = options.get("punctuation", "preserve")
    if punctuation not in ("preserve", "required", "none"):
        raise invalid("punctuation", "'preserve', 'required', or 'none'")

    wrap = options.get("wrap_column", 100 if section == "comments" or enabled else 0)
    if type(wrap) is not int or (wrap != 0 and wrap < 20):
        raise invalid("wrap_column", "0 or an integer of at least 20")

    multiline = options.get("multiline_style", "preserve")
    if multiline not in ("preserve", "block"):
        raise invalid("multiline_style", "'preserve' or 'block'")

    return TextPolicy(enabled, languages, initial, punctuation, wrap, multiline)
