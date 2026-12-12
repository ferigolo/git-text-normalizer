import json
import sys

from .translate_locally_support import detect_language, translation_model


def main():
    texts = json.load(sys.stdin)
    candidates = ("en", "pt")
    results = [
        translation_model("pt", "en").translate(text)
        if detect_language(text, candidates) == "pt" else text
        for text in texts
    ]
    json.dump(results, sys.stdout, ensure_ascii=True)


if __name__ == "__main__":
    main()
