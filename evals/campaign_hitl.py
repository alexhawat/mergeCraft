"""Transfer a verified blank draw to HITL and recover two sealed human label sets.

The caller owns the campaign lock, custody approvals and frozen patch verification.
The upload itself takes only approved routing and the exact bytes of the blank form.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator

from evals.adjudication_pair import compare_labels, render_sheet
from evals.campaign_builder import exclude_case
from mergecraft.evals.campaign import ALLOWED_CASE_LICENCES, MAX_LINE_SLACK, exclusion_reason_code
from mergecraft.evals.labelling import LabelSet, label_status_for_resolver, rater_key
from mergecraft.evidence.diff_coverage import parse_diff_toc
from mergecraft.utils.atomic_write import write_bytes_atomically

Document = dict[str, Any]
#: The approved entry of HITL's ``blind_workflows``. The digest is that of the definition
#: beside this module in canonical JSON, not of the file's bytes (see ``_workflow``).
WORKFLOW: Document = {
    "id": "mergecraft-independent",
    "version": 2,
    "digest": "8089b2317afa2d135104c303a7fb48c264410945ed49c0741fb80ca7d548b568",
}
_DEFINITION = Path(__file__).with_name("mergecraft-independent.json")
#: Fixed sentences for the refusals an operator can act on. A reply's body is never quoted.
_REFUSALS = {
    401: "the coordinator credential is unknown, expired or revoked",
    404: "blind review is off, or the credential has no access to this batch",
    409: "the action is closed or conflicts with the state of the run",
    422: "HITL did not accept the request",
}
_IDS = {f"case-{n:03}" for n in range(1, 85)}
_ROW = re.compile(
    r"\| `(case-[0-9]{3})` \| `([a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)` \| (https://github\.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+/pull/[1-9][0-9]*) \| `([a-f0-9]{12})` \| `([a-f0-9]{12})` \| `([A-Za-z0-9.-]+)` \|"
)


class _RefusedError(ValueError):
    """A refusal whose text is fixed, so it can be shown without exposing review content."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(data: Document) -> bytes:
    return (json.dumps(data, sort_keys=True, allow_nan=False) + "\n").encode()


def _require(condition: bool, message: str = "invalid HITL evidence") -> None:
    if not condition:
        raise ValueError(message)


def _unique(pairs: list[tuple[str, Any]]) -> Document:
    obj = dict(pairs)
    _require(len(pairs) == len(obj))
    return obj


def _decode(data: bytes) -> Document:
    doc: Document = json.loads(data.decode(), object_pairs_hook=_unique)
    _require(isinstance(doc, dict))
    return doc


def _keys(data: Document, *keys: str) -> None:
    _require(isinstance(data, dict) and data.keys() == set(keys))


def _identifier(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", name)) and name not in {
        ".",
        "..",
        "__proto__",
        "constructor",
        "prototype",
    }


def _workflow() -> Document:
    """The own copy of the pinned definition, checked against the digest HITL computes.

    HITL hashes the definition as UTF-8 JSON with sorted keys and no whitespace, so the
    layout of the file does not matter and any change of its content does.
    """
    definition = _decode(_DEFINITION.read_bytes())
    canonical = json.dumps(
        definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    own = {
        "id": definition.get("id"),
        "version": definition.get("version"),
        "digest": _digest(canonical.encode()),
    }
    _require(own == WORKFLOW, "changed HITL workflow")
    return definition


def _blank(value: Any) -> bool:
    """Whether HITL reads ``value`` as no answer."""
    if isinstance(value, dict):
        return all(map(_blank, value.values()))
    return value is None or value in ("", [])


def _shown(field: Document, answers: Document) -> bool:
    """Evaluate the two kinds of condition the pinned definition uses."""
    if "show_if" not in field:
        return True
    condition = dict(field["show_if"])
    answer = answers.get(condition.pop("answer"))
    ((test, expected),) = condition.items()
    _require(test in {"equals", "present"})
    return bool((answer is not None) == expected if test == "present" else answer == expected)


def _value(field: Document, value: Any) -> Any:
    """One answered field, checked as HITL checks it. An unknown field type is refused."""
    kind = field["type"]
    if kind == "group":
        return _fill(field["fields"], value)
    if kind == "choice":
        _require(value in [option["value"] for option in field["options"]])
        return value
    _require(kind in {"text", "textarea", "text_list"})
    texts = value if kind == "text_list" else [value]
    _require(isinstance(texts, list) and all(isinstance(text, str) and text for text in texts))
    _require(len(set(texts)) == len(texts) <= field.get("max", len(texts)))
    _require(
        all(
            len(text) <= field["max_length"] and re.search(field["pattern"], text) for text in texts
        )
    )
    return value


def _fill(fields: list[Document], value: Any) -> Document:
    """Return ``value`` in the one shape mergeCraft uses, or refuse what the form refuses.

    HITL returns an answer as it was sent and takes ``null``, ``""``, ``[]`` and ``{}`` for
    an absent one. Here an absent list is always ``[]`` and any other absent field is left
    out, so a clean label is ``{"class": "clean", "locations": []}`` whoever sent it.
    """
    _require(isinstance(value, dict) and value.keys() <= {field["name"] for field in fields})
    answers: Document = {}
    lists: Document = {}
    for field in fields:
        name = field["name"]
        given = value.get(name)
        if field["type"] == "text_list":
            lists[name] = []
        if _blank(given):
            _require(not (field.get("required") and _shown(field, answers)))
        else:
            _require(_shown(field, answers))
            answers[name] = _value(field, given)
    return lists | answers


@dataclass(frozen=True)
class HitlConfig:
    """Approved service origin, opaque run and two publication aliases by GitHub id."""

    endpoint: str
    run: str
    reviewers: dict[str, int]
    workflow_digest: str

    def __post_init__(self) -> None:
        url = urlsplit(self.endpoint)
        _require(
            bool(re.fullmatch(r"https?://(?:[A-Za-z0-9.-]+|\[::1\])(?::[0-9]+)?", self.endpoint))
            and bool(url.hostname)
            and url.port != 0
            and (url.scheme == "https" or url.hostname in ("127.0.0.1", "::1", "localhost")),
            "unsafe HITL endpoint",
        )
        _require(
            _identifier(self.run) and self.workflow_digest == WORKFLOW["digest"],
            "invalid HITL run or workflow",
        )
        names = list(self.reviewers)
        _require(
            len(names) == 2
            and len({rater_key(n) for n in names}) == 2
            and all(_identifier(n) for n in names)
            and all(type(v) is int and 0 < v < 2**63 for v in self.reviewers.values())
            and len(set(self.reviewers.values())) == 2,
            "invalid HITL reviewers",
        )
        try:
            label_status_for_resolver(names, names)
        except ValueError:
            raise ValueError("invalid HITL reviewer alias") from None


def parse_sheet(sheet: bytes) -> list[Document]:
    """Accept only the canonical blank form, including its second table and all headings."""
    rows = []
    items = []
    urls: set[str] = set()
    validator = Draft202012Validator(_workflow()["item"]["schema"])
    for line in sheet.decode().split("\n"):
        match = _ROW.fullmatch(line)
        if not match:
            continue
        name, repo, url, base, head, licence = match.groups()
        data = {"repo": repo, "pull_url": url, "base": base, "head": head, "licence": licence}
        _require(
            validator.is_valid(data)
            and licence in ALLOWED_CASE_LICENCES
            and url.startswith(f"https://github.com/{repo}/pull/")
            and url.lower() not in urls
            and not {".", ".."}.intersection(repo.split("/")),
            "invalid HITL sheet row",
        )
        urls.add(url.lower())
        items.append({"id": name, "data": data})
        rows.append(
            {
                "case_id": name,
                "provenance": {
                    "source_repo": repo,
                    "pull_url": url,
                    "base_sha": base,
                    "head_sha": head,
                    "licence_spdx": licence,
                },
            }
        )
    _require(
        len(items) == 84
        and {item["id"] for item in items} == _IDS
        and render_sheet(rows, "both raters use this sheet").encode() == sheet,
        "invalid HITL sheet",
    )
    return items


def _seal(path: Path, data: bytes) -> None:
    """Never silently repair or replace a receipt or a human original on restart."""
    _require(not path.is_symlink())
    if path.exists():
        _require(
            path.read_bytes() == data and not path.stat().st_mode & 0o222, "HITL archive mismatch"
        )
    else:
        write_bytes_atomically(path, data)
        path.chmod(0o400)


def _time(value: str) -> datetime:
    _require(
        bool(
            re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|\+00:00)",
                value,
            )
        )
    )
    return datetime.fromisoformat(value)


def _label(inputs: Path, name: str, answer: Any, form: Document) -> Document:
    """One label in mergeCraft's shape, on lines the case's own patch adds or keeps."""
    label = _fill(form["fields"], answer)
    if label["locations"]:
        patch = (inputs / "cases" / name / "task.patch").read_text()
        lines = {
            f"{file.path}:{line}" for file in parse_diff_toc(patch) for _, line in file.line_map
        }
        _require(set(label["locations"]) <= lines, "invalid HITL new-side location")
    return label


def _archive_slots(
    private: Path,
    inputs: Path,
    slots: list[Document],
    aliases: list[str],
    form: Document,
) -> tuple[Document, list[str]]:
    _require(
        isinstance(slots, list) and len(slots) == 2 and {s["alias"] for s in slots} == set(aliases)
    )
    hashes = {}
    finished = []
    for slot in slots:
        _keys(slot, "alias", "finished_at", "answers")
        _time(slot["finished_at"])
        finished.append(slot["finished_at"])
        answers = slot["answers"]
        _require(isinstance(answers, dict) and answers.keys() == _IDS)
        labels = {name: _label(inputs, name, answer, form) for name, answer in answers.items()}
        document = {"rater": slot["alias"], "labeled_at": slot["finished_at"], "cases": labels}
        LabelSet.model_validate(document)
        path = private / ("reviewer-a.json" if slot["alias"] == aliases[0] else "reviewer-b.json")
        data = _encode(document)
        hashes[path.name] = _digest(data)
        _seal(path, data)
    _seal(private / "hashes.json", _encode(hashes))
    return hashes, finished


def _settle(
    template: Document,
    decisions: Document,
    aliases: list[str],
    finished: list[str],
    inputs: Path,
    workflow: Document,
) -> dict[str, str]:
    cases = template["cases"]
    _require(
        isinstance(decisions, dict)
        and decisions.keys() == {key for key, case in cases.items() if case["final"] is None}
    )
    exclusions = {}
    latest = max(finished, key=_time)
    for name, row in decisions.items():
        _keys(row, "revision", "decision", "confirmations")
        _require(type(row["revision"]) is int and row["revision"] > 0)
        _keys(row["confirmations"], *aliases)
        times = list(row["confirmations"].values())
        _require(min(map(_time, times)) >= max(map(_time, finished)))
        signed = max(times, key=_time)
        latest = max(latest, signed, key=_time)
        decision = _fill(workflow["joint"]["fields"], row["decision"])
        if "exclude_reason" in decision:
            reason = decision["exclude_reason"]
            _require(reason == reason.strip() and exclusion_reason_code(reason) is not None)
            exclusions[name] = reason
        else:
            final = _label(inputs, name, decision["final"], workflow["form"])
            _require(final in cases[name]["raters"].values())
            cases[name].update(decision, agreed_by=aliases, date=_time(signed).date().isoformat())
    template.update(resolved_by=aliases, resolved_at=latest)
    return exclusions


def _check_exclusions(source: Path, private: Path, exclusions: dict[str, str]) -> None:
    """Apply the draw's exclusion rules to a copy of its records, before anything is sealed."""
    with tempfile.TemporaryDirectory(dir=private) as temp:
        stage = Path(temp)
        for name in ("cases.json", "selection.json"):
            shutil.copyfile(source / name, stage / name)
        for case, reason in sorted(exclusions.items()):
            (stage / "cases" / case).mkdir(parents=True)
            exclude_case(stage, case, reason)


def _materialize(
    inputs: Path, private: Path, resolution: Document, exclusions: dict[str, str]
) -> None:
    """Apply the existing exclusion policy to staged copies before touching the draw."""
    original = private / "original"
    source = original if original.exists() else inputs
    _require(not (inputs / "manifest.json").exists())
    _require(not (inputs / "labels").is_symlink())
    with tempfile.TemporaryDirectory(dir=private) as temp:
        stage = Path(temp) / "inputs"
        if exclusions:
            shutil.copytree(source, stage, symlinks=True)
        labels = stage / "labels"
        labels.mkdir(parents=True)
        for name in ("reviewer-a.json", "reviewer-b.json"):
            write_bytes_atomically(labels / name, (private / name).read_bytes())
        write_bytes_atomically(stage / "resolution.json", _encode(resolution))
        for case, reason in sorted(exclusions.items()):
            exclude_case(stage, case, reason)
        for label in labels.iterdir():
            _require(
                LabelSet.model_validate_json(label.read_bytes()).cases.keys()
                == _IDS - exclusions.keys()
            )
        paths = ["labels/reviewer-a.json", "labels/reviewer-b.json", "resolution.json"]
        if exclusions:
            paths.extend(["sheet.md", "cases.json", "selection.json"])
        expected = {key: _digest((stage / key).read_bytes()) for key in paths}
        _seal(private / "retained.json", _encode(expected))
        if exclusions and not original.exists():
            inputs.rename(original)
            try:
                stage.rename(inputs)
            except OSError:
                original.rename(inputs)
                raise
        elif exclusions and not inputs.exists():
            # An interruption after archiving the draw leaves no destination.
            # Rebuild from the original and the verified retained receipt.
            stage.rename(inputs)
        elif not exclusions:
            folder = inputs / "labels"
            folder.mkdir(exist_ok=True)
            for key in paths:
                if not (inputs / key).exists():
                    write_bytes_atomically(inputs / key, (stage / key).read_bytes())
        for key in paths:
            _require(
                not (inputs / key).is_symlink()
                and _digest((inputs / key).read_bytes()) == expected[key]
            )


def _progress(private: Path, status: Document) -> Document:
    """One content-free alert after a day without a change, across invocations."""
    path = private / "progress.json"
    previous = _decode(path.read_bytes()) if path.exists() else {}
    now = time.time()
    if previous.get("status") != status:
        write_bytes_atomically(path, _encode({"status": status, "since": now}))
    elif now - previous["since"] >= 86400 and not previous.get("alerted"):
        write_bytes_atomically(path, _encode(previous | {"alerted": True}))
        return status | {"alert": "HITL progress stalled"}
    return status


class CampaignHitl:
    """Count-only polling and deterministic recovery of the original review artifacts."""

    def __init__(self, config: HitlConfig, *, transport: httpx.BaseTransport | None = None) -> None:
        self.config = config
        self.transport = transport

    def _request(self, path: str, body: bytes | None = None) -> Document:
        headers = {"Accept-Encoding": "identity"}
        token = os.environ.get("HITL_BLIND_TOKEN", "")
        _require(
            bool(re.fullmatch("hitl_blind_[0-9a-f]{64}", token)),
            "HITL blind coordinator token required",
        )
        headers["Authorization"] = "Bearer " + token
        if body is not None:
            headers.update(
                {
                    "Content-Type": "application/json",
                    "Idempotency-Key": _digest(path.encode() + body),
                }
            )
        with httpx.Client(
            transport=self.transport, trust_env=False, follow_redirects=False, timeout=10
        ) as client:
            for attempt in range(3):
                try:
                    url = f"{self.config.endpoint}/api/v1/{path}"
                    with client.stream(
                        "GET" if body is None else "POST", url, headers=headers, content=body
                    ) as response:
                        if response.status_code == 200:
                            _require(
                                response.headers.get("content-encoding", "identity") == "identity"
                            )
                            data = bytearray()
                            for chunk in response.iter_bytes():
                                data.extend(chunk)
                                _require(len(data) <= 32 * 1024 * 1024)
                            return _decode(bytes(data))
                        status = response.status_code
                        if status not in {429, 502, 503, 504}:
                            raise _RefusedError(
                                _REFUSALS.get(status, f"HITL request refused with status {status}")
                            )
                except httpx.TransportError:
                    if attempt == 2:
                        raise ValueError("HITL unavailable") from None
                if attempt < 2:
                    time.sleep((100 + secrets.randbelow(200)) * 2**attempt / 1000)
        raise ValueError("HITL unavailable")

    def check(self) -> None:
        """Check the credential and that HITL offers exactly the own copy of the workflow.

        Anyone allowed to load workflows could have taken its id first, so a server that
        advertises another version or digest is refused, as is one from before version 2.
        """
        _workflow()
        try:
            meta = self._request("meta")
        except _RefusedError as refusal:
            raise _RefusedError(f"HITL independent workflow unavailable: {refusal}") from None
        except (ValueError, RecursionError, httpx.HTTPError):
            raise ValueError("HITL independent workflow unavailable") from None
        try:
            _require(
                meta["features"]["blind_review_v1"] is True
                and isinstance(meta["blind_workflows"], list)
                and any(_encode(w) == _encode(WORKFLOW) for w in meta["blind_workflows"])
            )
        except (ValueError, TypeError, KeyError, RecursionError):
            raise _RefusedError(
                "HITL independent workflow unavailable: turn blind review on there, load and "
                f"approve {WORKFLOW['id']} version {WORKFLOW['version']} from the same definition"
            ) from None

    def advance(
        self,
        root: Path,
        *,
        sheet_sha256: str,
        slack: int,
        approved_exclusions_sha256: str | None = None,
        poll_seconds: float = 0,
    ) -> Document:
        """Call only after verify_draw. Return counts or a gate, never review content."""
        try:
            return self._advance(
                root, sheet_sha256, slack, approved_exclusions_sha256, poll_seconds
            )
        except _RefusedError as refusal:
            raise ValueError(f"HITL transfer blocked: {refusal}") from None
        except (
            ValueError,
            TypeError,
            KeyError,
            RecursionError,
            OverflowError,
            OSError,
            httpx.HTTPError,
        ):
            raise ValueError(
                "HITL transfer blocked. Verify service, credentials and sealed evidence."
            ) from None

    def _advance(
        self, root: Path, sha: str, slack: int, approval: str | None, poll_seconds: float
    ) -> Document:
        self.check()
        private = root / "hitl"
        inputs = root / "inputs"
        _require(
            not private.is_symlink()
            and not inputs.is_symlink()
            and type(slack) is int
            and 0 <= slack <= MAX_LINE_SLACK
        )
        private.mkdir(mode=0o700, exist_ok=True)
        _require(not (private / "original").is_symlink() and not private.stat().st_mode & 0o077)
        if not (private / "retained.json").exists():
            _require(
                not any(
                    (inputs / name).exists()
                    for name in ("labels", "resolution.json", "manifest.json")
                )
            )
        source = private / "original" if (private / "original").exists() else inputs
        sheet = source / "sheet.md"
        _require(not sheet.is_symlink())
        raw = sheet.read_bytes()
        _require(_digest(raw) == sha)
        aliases = sorted(self.config.reviewers)
        body = _encode(
            {
                "run": self.config.run,
                "workflow": WORKFLOW,
                "reviewers": self.config.reviewers,
                "items": parse_sheet(raw),
            }
        )
        digest = _digest(body)
        _seal(
            private / "intent.json",
            _encode(
                {"digest": digest, "sheet": sha, "slack": slack, "endpoint": self.config.endpoint}
            ),
        )
        receipt = private / "batch.json"
        created = (
            _decode(receipt.read_bytes()) if receipt.exists() else self._request("blind", body)
        )
        _keys(created, "batch", "digest")
        _require(created["digest"] == digest and _identifier(created["batch"]))
        _seal(receipt, _encode(created))
        route = f"blind/{created['batch']}/"

        def get(name: str, *keys: str) -> Document:
            data = self._request(route + name)
            _keys(data, "batch", "digest", *keys)
            _require(data.pop("batch") == created["batch"] and data.pop("digest") == digest)
            return data

        def status() -> Document:
            data = get("status", "state", "counts", "locked", "unresolved")
            counts, locked, state, n = (
                data["counts"],
                data["locked"],
                data["state"],
                data["unresolved"],
            )
            _keys(counts, *aliases)
            _require(all(type(v) is int and 0 <= v <= 84 for v in counts.values()))
            _require(
                isinstance(locked, list)
                and len(locked) == len(set(locked))
                and all(counts[k] == 84 for k in locked)
            )
            _require(
                state in {"collecting", "released", "resolving", "complete"}
                and (state == "collecting") == (len(locked) < 2)
            )
            _require(type(n) is int and 0 <= n <= 84 and (state == "resolving") == (n > 0))
            return data

        progress = status()
        deadline = time.monotonic() + min(poll_seconds, 60)
        while progress["state"] in {"collecting", "resolving"} and time.monotonic() < deadline:
            time.sleep(min(1 + secrets.randbelow(1000) / 1000, max(0, deadline - time.monotonic())))
            progress = status()
        if progress["state"] == "collecting":
            _require(not (private / "hashes.json").exists())
            return _progress(private, progress)
        if progress["state"] == "resolving" and (private / "opened.json").exists():
            _require(not (private / "settlement.json").exists())
            _require(
                progress["unresolved"]
                <= _decode((private / "opened.json").read_bytes())["unresolved"]
            )
            return _progress(private, progress)

        workflow = _workflow()
        slots = get("export", "slots")["slots"]
        hashes, finished = _archive_slots(private, source, slots, aliases, workflow["form"])
        comparison = private / "comparison.json"
        if comparison.exists():
            saved = _decode(comparison.read_bytes())
        else:
            with tempfile.TemporaryDirectory(dir=private) as temp:
                copies = Path(temp)
                for name in hashes:
                    shutil.copyfile(private / name, copies / name)
                template, agreement = compare_labels(
                    copies / "reviewer-a.json", copies / "reviewer-b.json", slack=slack
                )
            saved = {"template": template, "agreement": agreement, "hashes": hashes}
        _require(saved["hashes"] == hashes)
        _seal(comparison, _encode(saved))
        _seal(private / "comparison.sha256", _digest(_encode(saved)).encode())
        _seal(private / "agreement.json", _encode(saved["agreement"]))
        template = saved["template"]
        ids = sorted(key for key, case in template["cases"].items() if case["final"] is None)
        differences = _encode({"digest": digest, "ids": ids})
        _seal(private / "differences.json", differences)
        opened = private / "opened.json"
        if not opened.exists():
            result = self._request(route + "differences", differences)
            _keys(result, "unresolved")
            _require(type(result["unresolved"]) is int and result["unresolved"] == len(ids))
            _seal(opened, _encode(result))
            progress = status()
        _seal(opened, _encode({"unresolved": len(ids)}))
        if progress["state"] == "resolving":
            _require(progress["unresolved"] <= len(ids))
            return _progress(private, progress)
        _require(progress["state"] == "complete")
        decisions = get("settlement", "decisions")["decisions"]
        exclusions = _settle(template, decisions, aliases, finished, source, workflow)
        _check_exclusions(source, private, exclusions)
        _seal(private / "settlement.json", _encode(decisions))
        if exclusions:
            data = _encode(exclusions)
            _seal(private / "exclusions.json", data)
            if approval != _digest(data):
                return progress | {"state": "exclusions", "exclusions_sha256": _digest(data)}
        _materialize(inputs, private, template, exclusions)
        return progress
