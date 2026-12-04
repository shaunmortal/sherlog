"""Convert a remote .tar.gz of OTel-layout cases (the RCABench FSE'26 benchmark, 13.4 GB) without storing it: the
archive is read once with HTTP range requests, each case is unpacked to a scratch folder, converted by
otel_convert.py (blind, as for OPS-Lite) and deleted before the next.

    python -I scripts/benchmark/otel_stream.py URL DOCS_DIR RUNS_DIR SCRATCH_DIR [PREFIX] [MD5]

With MD5 (the archive's published checksum), every byte read is hashed and the run fails loudly if the archive read
was not that file: a mirror can be used for speed without trusting it.

Each case is named by a hash of its directory name (the names say the fault), so ids are stable however the run is
interrupted; RUNS_DIR/ids.jsonl maps them back and RUNS_DIR/answers.jsonl holds the ground truth
(injection.json's ground_truth.service), for scoring only. A re-run skips cases already converted.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adapter  # noqa: E402
import fetch  # noqa: E402
import otel_convert  # noqa: E402

KEPT = {"env.json", "injection.json",
        *(f"{w}_{k}.parquet" for w in ("normal", "abnormal") for k in ("metrics", "traces", "logs"))}
BUFFER = 32 << 20  # bytes per range request
REFRESHES = 5  # fresh links fetched for one read before it fails


class Hashed(fetch.RemoteFile):
    """A remote file whose bytes are hashed as they are read, in order."""

    def __init__(self, url: str):
        super().__init__(url)
        self.origin = url
        self.md5 = hashlib.md5()  # noqa: S324  (a published checksum to compare with, not security)

    def read(self, n: int = -1) -> bytes:
        for attempt in range(REFRESHES + 1):
            try:
                data = super().read(n)
                break
            except urllib.error.HTTPError as e:  # a mirror's signed link expires during a long read
                if e.code not in (401, 403, 410) or attempt == REFRESHES:
                    raise
                with urllib.request.urlopen(urllib.request.Request(self.origin, method="HEAD"), timeout=60) as r:
                    self.url = r.url
        self.md5.update(data)
        return data


def case_id(name: str, prefix: str) -> str:
    return f"{prefix}-{hashlib.sha256(name.encode()).hexdigest()[:10]}"


def truth_of(case: Path) -> list[str]:
    gt = json.loads((case / "injection.json").read_text()).get("ground_truth") or {}
    truth = gt.get("service") or []
    return sorted({adapter.service_name(s) for s in ([truth] if isinstance(truth, str) else truth)})


def finish(case: Path, docs: Path, runs: Path, prefix: str) -> None:
    cid = case_id(case.name, prefix)
    if (case / "env.json").exists() and (case / "injection.json").exists():
        otel_convert.convert_into(case, cid, docs)
        with (runs / "answers.jsonl").open("a") as f:
            f.write(json.dumps({"case_id": cid, "services": truth_of(case)}) + "\n")
        with (runs / "ids.jsonl").open("a") as f:
            f.write(json.dumps({"case_id": cid, "name": case.name}) + "\n")
    shutil.rmtree(case, ignore_errors=True)


def main() -> None:
    url, docs, runs, scratch = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
    prefix = sys.argv[5] if len(sys.argv) > 5 else "fse"
    expected = sys.argv[6] if len(sys.argv) > 6 else None
    for d in (docs, runs, scratch):
        d.mkdir(parents=True, exist_ok=True)
    done = {json.loads(line)["case_id"] for line in (runs / "ids.jsonl").read_text().splitlines()} \
        if (runs / "ids.jsonl").exists() else set()
    remote = Hashed(url)
    stream = io.BufferedReader(remote, buffer_size=BUFFER)
    current: Path | None = None
    seen = 0
    with tarfile.open(fileobj=stream, mode="r|gz") as tar:
        for member in tar:
            parts = Path(member.name).parts
            if not parts or Path(member.name).is_absolute() or parts[0] in (".", "..") or ".." in parts:
                continue  # an archive member never writes outside the scratch folder
            name = parts[0]
            if current is None or current.name != name:
                if current is not None:
                    finish(current, docs, runs, prefix)
                    seen += 1
                    print(f"{seen} cases", flush=True) if seen % 25 == 0 else None
                current = scratch / name
            if (member.isfile() and len(parts) == 2 and parts[1] in KEPT
                    and case_id(name, prefix) not in done):
                current.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                with (current / parts[1]).open("wb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)
    if current is not None:
        finish(current, docs, runs, prefix)
    while stream.read(BUFFER):  # the rest of the archive, so the checksum covers every byte
        pass
    got = remote.md5.hexdigest()
    (runs / "archive.md5").write_text(f"{got}  read {remote.pos} of {remote.size} bytes\n")
    if expected and (got != expected or remote.pos != remote.size):
        sys.exit(f"CHECKSUM MISMATCH: read {got}, published {expected}: discard {docs} and {runs}")
    print(f"finished: {seen + 1} cases, md5 {got}")


if __name__ == "__main__":
    main()
