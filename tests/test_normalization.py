import ast
import subprocess
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from git_text_normalizer import parsers
from git_text_normalizer import translate_comments as normalizer
from git_text_normalizer.config import read_policy
from git_text_normalizer.git_patch import apply_edits, make_patch
from git_text_normalizer.install_hook import has_tool_dependency
from git_text_normalizer.layout import line_suffix


def policies(options):
    return tuple(read_policy(options, section) for section in ("comments", "strings"))


class NormalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = parsers.parser_for("python")

    def setUp(self):
        self.enterContext(patch.object(normalizer, "parser_for", return_value=self.parser))

    def format(self, source, rows, options):
        settings = policies(options)
        transforms = [normalizer.transform_for(policy, None) for policy in settings]
        edits = normalizer.rewrite_edits("python", source, rows, settings, *transforms)
        return apply_edits(source, edits)

    def test_latin1_comment_preserved_on_and_off_staged_rows(self):
        source = b"# coding: latin-1\n# explica a a\xe7\xe3o\nx = 1\n"
        options = {"comments": {"translate": False, "punctuation": "required"}}
        for row in ({1}, {2}):
            with self.subTest(row=row):
                self.assertEqual(self.format(source, row, options), source)

    def test_code_fence_protects_all_lines_until_matching_delimiter(self):
        source = (
            b'# ````python\n# print("hello world")\n# ```\n'
            b"# still code\n# ````\n# explain this\n"
        )
        options = {"comments": {"translate": False, "punctuation": "required"}}
        expected = source.replace(b"explain this", b"explain this.")
        self.assertEqual(self.format(source, set(range(6)), options), expected)

    def test_existing_comments_that_fit_are_not_reflowed(self):
        source = b"if True:\n    # a short\n    # second line of txt\n    pass\n"
        options = {"comments": {"translate": False, "wrap_column": 24}}
        self.assertEqual(self.format(source, {1, 2}, options), source)

    def test_wrapped_literal_preserves_value_and_trailing_code(self):
        source = b'x("hello hello hello hello hello hello hello") + tail'
        options = {
            "comments": {"translate": False, "wrap_column": 0},
            "strings": {"wrap_column": 24},
        }
        updated = self.format(source, {0}, options)
        self.assertIn(b"\n", updated)
        self.assertTrue(updated.endswith(b" + tail"))
        self.assertEqual(ast.dump(ast.parse(updated)), ast.dump(ast.parse(source)))

    def test_eligible_translation_rewrites_only_the_affected_file(self):
        unchanged = b"# existing comment\nx = 1\n"
        original = b"# traduzir isto\n"
        updated = b"# translate this\n"
        staged = [
            (b"unchanged.py", "python", unchanged, {1}),
            (b"translated.py", "python", original, {0}),
        ]
        def translate(requests):
            return dict.fromkeys(requests, "translate this")

        with (
            patch.object(normalizer, "staged_files", return_value=iter(staged)),
            patch.object(normalizer, "translate_batch", side_effect=translate),
            patch.object(normalizer, "source_nodes", wraps=normalizer.source_nodes) as parse,
        ):
            result = list(normalizer.staged_rewrites(policies({})))
        self.assertEqual(
            [call.args[2] for call in parse.call_args_list],
            [unchanged, original, original, updated],
        )
        self.assertEqual(len(result), 1)
        path, before, edits = result[0]
        self.assertEqual(path, b"translated.py")
        self.assertEqual(apply_edits(before, edits), updated)

    def test_formatting_only_updates_the_index_and_working_copy(self):
        with TemporaryDirectory() as temporary, chdir(temporary), redirect_stdout(StringIO()):
            normalizer.git("init", "-q")
            path = Path("example.py")
            path.write_bytes(b"# please wait\n")
            normalizer.git("add", "--", str(path))
            Path(".git-text-normalizer.toml").write_text(
                '[comments]\ntranslate = false\npunctuation = "required"\n', encoding="utf-8"
            )
            with patch.object(normalizer, "translate_batch") as translate:
                normalizer.main()
            translate.assert_not_called()
            self.assertEqual(path.read_bytes(), b"# please wait.\n")
            self.assertEqual(normalizer.git("show", ":example.py"), path.read_bytes())


class PatchTests(unittest.TestCase):
    def test_bounded_patch_for_repeated_lines(self):
        source = b"# old comment\n" + b"item = 0\n" * 10_000
        patch_bytes = make_patch(b"example.py", source, [(2, 13, b"new comment")])
        self.assertIn(b"@@ -1,4 +1,4 @@\n", patch_bytes)
        self.assertLess(len(patch_bytes), 250)

    def test_git_applies_separated_hunks_with_crlf_and_no_final_newline(self):
        source = b"# Old\r\n" + b"item = 0\r\n" * 12 + b"# Old tail"
        tail = source.rfind(b"Old")
        edits = [(2, 5, b"New\r\n# Another"), (tail, tail + 3, b"New")]
        name = 'café "staged".py'
        patch_bytes = make_patch(name.encode(), source, edits)
        self.assertEqual(patch_bytes.count(b"@@ -"), 2)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / name
            path.write_bytes(source)
            command = ["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false"]
            subprocess.run([*command, "init", "-q"], cwd=root, check=True)
            subprocess.run([*command, "add", "--", name], cwd=root, check=True)
            subprocess.run([*command, "apply", "--index"], cwd=root, input=patch_bytes, check=True)
            indexed = subprocess.check_output([*command, "show", f":{name}"], cwd=root)
            self.assertEqual(indexed, b"# New\r\n# Another\r\n" + b"item = 0\r\n" * 12 + b"# New tail")
            self.assertEqual(path.read_bytes(), indexed)

    def test_line_suffix_with_crlf_and_at_end_of_file(self):
        source = b"left right\r\nlast line"
        self.assertEqual(line_suffix(source, 5), b"right\r")
        self.assertEqual(line_suffix(source, 12), b"last line")
        self.assertEqual(line_suffix(source, len(source)), b"")


class ConfigurationTests(unittest.TestCase):
    def test_invalid_section_uses_a_handled_error_type(self):
        with self.assertRaisesRegex(RuntimeError, "must be a TOML table"):
            read_policy({"comments": False}, "comments")

    def test_installer_recognizes_normalized_requirement_name(self):
        with TemporaryDirectory() as temporary:
            project = Path(temporary) / "pyproject.toml"
            project.write_text('[project]\ndependencies = ["git.text.normalizer>=0.1"]\n', encoding="utf-8")
            self.assertTrue(has_tool_dependency(project))
