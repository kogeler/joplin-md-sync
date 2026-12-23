"""Note history rebuilt from patches that Joplin's own Revision model produced."""

# ruff: noqa: RUF001 - the reference patches contain Cyrillic text.

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from joplin_md_sync.errors import ApiError
from joplin_md_sync.revisions import rebuild_revision

# Output of Revision.createTextPatch in @joplin/lib 3.7. The second patch splits
# an emoji between its surrogates, because JavaScript counts UTF-16 units.
VERSIONS = (
    (
        '# План 😀\n\nпервая строка\nsecond line "quoted" 100% done\nfiller text. filler text. filler text. filler text. filler text. filler text. filler text. filler text. ',
        '[{"diffs":[[1,"# План 😀\\n\\nпервая строка\\nsecond line \\"quoted\\" 100% done\\nfiller text. filler text. filler text. filler text. filler text. filler text. filler text. filler text. "]],"start1":0,"start2":0,"length1":0,"length2":160}]',
    ),
    (
        '# План 😃\n\nпервая СТРОКА\nsecond line "quoted" 100% done\nfiller text. filler text. filler text. filler text. filler text. filler text. filler text. filler text. \nend 👍🏽',
        '[{"diffs":[[0,"ан \\ud83d"],[-1,"\\ude00"],[1,"\\ude03"],[0,"\\n\\nпе"]],"start1":4,"start2":4,"length1":9,"length2":9},{"diffs":[[0,"вая "],[-1,"строка"],[1,"СТРОКА"],[0,"\\nsec"]],"start1":14,"start2":14,"length1":14,"length2":14},{"diffs":[[0,". filler text. filler text. "],[1,"\\nend 👍🏽"]],"start1":132,"start2":132,"length1":28,"length2":37}]',
    ),
    (
        "short",
        '[{"diffs":[[-1,"# План 😃\\n\\nпервая СТРОКА\\nsecond line \\"quoted\\" 100% done\\nfiller text. filler text. filler text. filler text. filler text. filler text. filler text. filler text. \\nend 👍🏽"],[1,"short"]],"start1":0,"start2":0,"length1":169,"length2":5}]',
    ),
)


def _chain() -> dict[str, dict[str, Any]]:
    return {
        f"r{index}": {
            "id": f"r{index}",
            "parent_id": f"r{index - 1}" if index else "",
            "body_diff": patch,
        }
        for index, (_, patch) in enumerate(VERSIONS)
    }


@pytest.mark.parametrize("index", range(len(VERSIONS)))
def test_every_version_matches_the_text_joplin_saved(index: int) -> None:
    chain = _chain()
    assert rebuild_revision(chain[f"r{index}"], chain.get)["body"] == VERSIONS[index][0]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"parent_id": "gone"}, "missing"),
        ({"parent_id": "r1"}, "missing"),
        ({"encryption_applied": 1}, "encrypted"),
        ({"body_diff": VERSIONS[2][1]}, "does not match"),
        ({"body_diff": "@@ -0,0 +1 @@"}, "cannot be rebuilt"),
        ({"metadata_diff": "[]"}, "cannot be rebuilt"),
    ],
)
def test_broken_history_is_an_error_instead_of_wrong_text(
    changes: dict[str, Any], reason: str
) -> None:
    chain = _chain()
    chain["r1"].update(changes)
    with pytest.raises(ApiError, match=reason) as error:
        rebuild_revision(chain["r1"], chain.get)
    assert error.value.code == "REVISION_UNREADABLE"
