import shutil

import pytest

from repopilot.patches.applicability import (
    check_patch_applicability,
)

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None,
    reason="Git executable is required.",
)


def valid_diff():
    return (
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1 +1 @@\n"
        "-print('hello')\n"
        "+print('hello world')\n"
    )


def test_applicable_patch_is_accepted():
    result = check_patch_applicability(
        valid_diff(),
        {"src/app.py": "print('hello')\n"},
    )

    assert result.applicable is True
    assert "applicable" in result.message.lower()


def test_patch_with_incorrect_source_context_is_rejected():
    result = check_patch_applicability(
        valid_diff(),
        {"src/app.py": "print('different content')\n"},
    )

    assert result.applicable is False


def test_patch_does_not_modify_supplied_source_files():
    original = "print('hello')\n"

    check_patch_applicability(
        valid_diff(),
        {"src/app.py": original},
    )

    assert original == "print('hello')\n"


def test_patch_for_unapproved_file_is_rejected():
    diff = (
        "--- a/src/other.py\n"
        "+++ b/src/other.py\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )

    with pytest.raises(ValueError):
        check_patch_applicability(
            diff,
            {"src/app.py": "print('hello')\n"},
        )


def test_empty_source_files_are_rejected():
    with pytest.raises(ValueError):
        check_patch_applicability(valid_diff(), {})