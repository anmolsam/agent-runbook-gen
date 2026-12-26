from typing import Any

import pytest

from agent_runbook_gen import Runbook, generate_runbook, sample_manifest


@pytest.fixture
def manifest() -> dict[str, Any]:
    return sample_manifest()


@pytest.fixture
def book(manifest: dict[str, Any]) -> Runbook:
    return generate_runbook(manifest)


@pytest.fixture
def document(book: Runbook) -> dict[str, Any]:
    return book.to_dict()
