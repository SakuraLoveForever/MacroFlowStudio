"""Read-only verification requiring retained local raw outputs and sandboxes."""
from pathlib import Path
import gzip, hashlib, json, sys
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.benchmark_reference_move import check_run
def main():
    folder = Path(__file__).resolve().parent
    summary = json.loads((folder / "final-summary.json").read_text(encoding="utf-8"))
    raw = gzip.decompress((folder / "final-evidence.json.gz").read_bytes())
    assert hashlib.sha256(raw).hexdigest() == summary["evidence_sha256"]
    run = ROOT / summary["run"]
    assert (run / "evidence.json").read_bytes() == raw
    for row in summary["samples"]:
        assert hashlib.sha256(Path(row["raw_output_path"]).read_bytes()).hexdigest() == row["raw_output_file_sha256"]
    print(check_run(run))
if __name__ == "__main__": main()
