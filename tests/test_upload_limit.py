"""The chat upload limit of the viewer ingress, which the chart renders.

`channels.limits.max_attachment_bytes` is the one limit of a chat upload: the
composer refuses a larger file in the page, the chat route of the viewer
answers `413` and names the limit, and the viewer ingress must let a body of
that size through, so the application and not the proxy is what refuses a
larger one. The page and the route are asserted where they run
(`gateway/tests/test_viewer_api_chat.py`, `Composer.test.tsx`,
`ChatPage.test.tsx`); the annotation is asserted here, which needs helm, so
these tests run in the `chart` job of CI.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "charts" / "joshua"
# One installation that renders, with the ingress of the channels container.
VALUES = CHART / "ci" / "test-values.yaml"
# The annotation that tells nginx how large a body it may pass on.
BODY_SIZE = "nginx.ingress.kubernetes.io/proxy-body-size"
# The default of the config key, 25 MiB.
DEFAULT_BYTES = 26214400
MIB = 1024 * 1024

needs_helm = pytest.mark.skipif(
    shutil.which("helm") is None, reason="helm renders the chart; the chart job of CI has it"
)


def config(limit: int | None) -> str:
    """A joshua.yaml for the chart, with the upload limit or without it."""
    body = "name: Test House\ntimezone: UTC\npeople:\n  - id: alex\n    name: Alex\n"
    if limit is None:
        return body
    return f"{body}channels:\n  limits:\n    max_attachment_bytes: {limit}\n"


def render(tmp_path: Path, values: dict[str, Any]) -> dict[str, Any]:
    """The viewer Ingress of an installation with these values."""
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values))
    out = subprocess.run(
        ["helm", "template", "joshua", str(CHART), "-f", str(VALUES), "-f", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    objects = [o for o in yaml.safe_load_all(out.stdout) if o]
    viewer = [
        o for o in objects if o["kind"] == "Ingress" and o["metadata"]["name"] == "joshua-viewer"
    ]
    assert len(viewer) == 1
    return viewer[0]


def viewer_values(limit: int | None, annotations: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "config": config(limit),
        "viewer": {
            "enabled": True,
            "ingress": {
                "enabled": True,
                "className": "nginx",
                "host": "joshua-viewer.example.com",
                "annotations": annotations or {},
            },
        },
    }


def size_bytes(value: str) -> int:
    """The annotation as nginx reads it: whole mebibytes."""
    assert value.endswith("m")
    return int(value[:-1]) * MIB


@needs_helm
@pytest.mark.parametrize("limit", [DEFAULT_BYTES, 50 * MIB, 8 * MIB])
def test_the_viewer_ingress_passes_a_body_of_the_configured_limit(tmp_path, limit) -> None:
    """The annotation follows the config key, and leaves room for the text of
    the message and the multipart headers beside the file."""
    ingress = render(tmp_path, viewer_values(limit))
    allowed = size_bytes(ingress["metadata"]["annotations"][BODY_SIZE])
    assert allowed > limit
    assert allowed <= limit + 3 * MIB


@needs_helm
def test_a_config_that_sets_no_limit_renders_the_default(tmp_path) -> None:
    ingress = render(tmp_path, viewer_values(None))
    assert size_bytes(ingress["metadata"]["annotations"][BODY_SIZE]) > DEFAULT_BYTES


@needs_helm
def test_an_annotation_of_the_operator_wins(tmp_path) -> None:
    """The operator's own size stays, beside the annotations they set."""
    ingress = render(
        tmp_path,
        viewer_values(
            DEFAULT_BYTES,
            {BODY_SIZE: "64m", "cert-manager.io/cluster-issuer": "letsencrypt-prod"},
        ),
    )
    annotations = ingress["metadata"]["annotations"]
    assert annotations[BODY_SIZE] == "64m"
    assert annotations["cert-manager.io/cluster-issuer"] == "letsencrypt-prod"
