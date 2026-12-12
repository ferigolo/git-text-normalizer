import json
import sys
from functools import cache
from pathlib import Path

from langdetect import DetectorFactory
from langdetect.detector_factory import PROFILES_DIRECTORY
from langdetect.lang_detect_exception import LangDetectException

# Argos and LangDetect use different names for some language profiles.
DETECTOR_CODES = {"zh": "zh-cn", "zt": "zh-tw", "iw": "he"}


def detector_code(language):
    return DETECTOR_CODES.get(language, language)


@cache
def detector_factory(candidates):
    profiles = Path(PROFILES_DIRECTORY)
    factory = DetectorFactory()
    factory.set_seed(0)
    factory.load_json_profile([
        (profiles / detector_code(code)).read_text(encoding="utf-8")
        for code in candidates
    ])
    return factory


def detect_language(text, candidates):
    if len(candidates) == 1:
        return candidates[0]
    detector = detector_factory(candidates).create()
    detector.append(text)
    try:
        detected = detector.detect()
    except LangDetectException:
        return None
    return next(code for code in candidates if detector_code(code) == detected)


@cache
def translation_model(source, target):
    from argostranslate.translate import get_installed_languages

    languages = {language.code: language for language in get_installed_languages()}
    if source in languages and target in languages:
        model = languages[source].get_translation(languages[target])
        if model is not None:
            return model
    raise RuntimeError(
        f"The {source} to {target} translation model is missing. "
        "Run git-text-normalizer-setup --install."
    )


def translate_request(request):
    text, source, target, auto_sources = request
    if source == "auto":
        candidates = tuple(sorted({*auto_sources, target}))
        source = detect_language(text, candidates)
    if source is None or source == target:
        return text
    return translation_model(source, target).translate(text)


def main():
    requests = json.load(sys.stdin)
    json.dump([translate_request(request) for request in requests], sys.stdout, ensure_ascii=True)


if __name__ == "__main__":
    main()
