from __future__ import annotations

import pytest

from local_ai_infra.security import cvss, purl, versions
from local_ai_infra.security.cvss import Severity


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1:8.9p1-3ubuntu0.6", "1:8.9p1-3ubuntu0.10", -1),
        ("1.0~rc1-1", "1.0-1", -1),
        ("2.35-0ubuntu3.8", "2.35-0ubuntu3.10", -1),
        ("1:1.0-1", "2.0-1", 1),
        ("1.5.19-20", "1.5.19-20", 0),
        ("1.2.3+dfsg-1", "1.2.3-1", 1),
    ],
)
def test_compare_deb(a: str, b: str, expected: int) -> None:
    assert versions.compare_deb(a, b) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1:2.9-5.el9", "1:2.10-2.el9", -1),
        ("0:2.2.10-12.el9_0", "2.2.10-12.el9", 1),
        ("1.0~rc1-1", "1.0-1", -1),
        ("3.0.7-27.el9", "3.0.7-27.el9", 0),
        ("1.0^git1-1", "1.0-1", 1),
    ],
)
def test_compare_rpm(a: str, b: str, expected: int) -> None:
    assert versions.compare_rpm(a, b) == expected


def test_llamacpp_builds_and_semver() -> None:
    assert versions.in_range("b8000", "< b8492", "llamacpp")
    assert not versions.in_range("b12977", "< b8492", "llamacpp")
    assert versions.in_range("b10500", ">= b10398, < b11301", "llamacpp")
    assert versions.in_range("b3426", "<=b3426", "llamacpp")
    assert versions.in_range("b2715", "b2715", "llamacpp")  # bare version = equality
    with pytest.raises(ValueError, match=r"llama\.cpp build"):
        versions.in_range("b12977", "<26a48ad", "llamacpp")  # commit-based range


def test_ollama_semver_ranges() -> None:
    assert versions.in_range("0.30.1", ">= 0.30.0, <= 0.33.2", "semver")
    assert versions.in_range("v0.6.2", "< 0.17.1", "semver")
    assert not versions.in_range("0.40.22", "< 0.35.0", "semver")
    assert versions.compare_semver("1.0.0-rc1", "1.0.0") == -1


def test_pep440() -> None:
    assert versions.in_range("3.1.4", ">= 3.0.0, <= 3.1.4", "pep440")
    assert not versions.in_range("3.1.6", "<= 3.1.5", "pep440")
    assert versions.in_range("0.10.1.1", ">= 0.10.1, < 0.14.0", "pep440")
    assert versions.compare_pep440("2.0rc1", "2.0") == -1
    with pytest.raises(ValueError, match="invalid version constraint"):
        versions.in_range("1.0", "between 1 and 2", "pep440")


@pytest.mark.parametrize(
    ("vector", "score"),
    [
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
        ("CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:H/A:H", 8.1),
        ("CVSS:3.1/AV:L/AC:L/PR:L/UI:R/S:C/C:H/I:N/A:N", 5.9),
        ("CVSS:3.1/AV:L/AC:H/PR:L/UI:R/S:U/C:N/I:H/A:N", 4.4),
        ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
    ],
)
def test_cvss_v3_base_score(vector: str, score: float) -> None:
    assert cvss.v3_base_score(vector) == score


def test_cvss_v4_uses_published_score_and_severity_labels() -> None:
    v4 = cvss.from_vector(
        "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", 9.3, "CNA"
    )
    assert v4.score == 9.3
    assert v4.severity is Severity.CRITICAL
    unscored = cvss.from_vector("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N")
    assert unscored.score is None
    assert unscored.severity is Severity.UNKNOWN
    v3 = cvss.from_vector("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H")
    assert cvss.best([v3, v4]) is v4
    assert Severity.parse("Moderate") is Severity.MEDIUM
    assert Severity.parse("important") is Severity.HIGH
    assert Severity.parse("negligible") is Severity.LOW
    assert Severity.parse(None) is Severity.UNKNOWN
    with pytest.raises(ValueError, match="not a CVSS vector"):
        cvss.parse_vector("AV:N/AC:L")


def test_purls() -> None:
    assert purl.pypi("Jinja2", "3.1.6") == "pkg:pypi/jinja2@3.1.6"
    assert purl.pypi("typing_extensions", "4.1") == "pkg:pypi/typing-extensions@4.1"
    assert (
        purl.docker("docker.io/vllm/vllm-openai", "sha256:626d")
        == "pkg:docker/vllm/vllm-openai@sha256%3A626d"
    )
    assert purl.docker("nvcr.io/nvidia/k8s/dcgm-exporter", "4.10.0").endswith(
        "?repository_url=nvcr.io"
    )
    assert purl.github("ggml-org", "llama.cpp", "b12977") == "pkg:github/ggml-org/llama.cpp@b12977"
    assert (
        purl.huggingface("Qwen/Qwen2.5-0.5B-Instruct", "7AE5")
        == "pkg:huggingface/Qwen/Qwen2.5-0.5B-Instruct@7ae5"
    )
    assert (
        purl.deb(
            "openssh-client", "1:8.9p1-3ubuntu0.10", vendor="ubuntu", arch="amd64", distro="jammy"
        )
        == "pkg:deb/ubuntu/openssh-client@1%3A8.9p1-3ubuntu0.10?arch=amd64&distro=jammy"
    )
    assert (
        purl.rpm("bash", "5.1-6.el9", vendor="redhat", arch="x86_64", epoch="0", distro="rhel-9.4")
        == "pkg:rpm/redhat/bash@5.1-6.el9?arch=x86_64&distro=rhel-9.4"
    )
