"""Offline WER/CER scoring; never makes provider calls or prints transcript content."""

import argparse
import json
from pathlib import Path

from whatsapp_assistant.services.evaluation import transcript_metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--predictions", required=True, help="JSON mapping fixture IDs to transcripts"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    fixtures = json.loads(
        (root / "tests/fixtures/speech_evaluation.json").read_text(encoding="utf-8")
    )
    predictions = json.loads(Path(args.predictions).read_text(encoding="utf-8"))
    results = [
        {
            "id": item["id"],
            "language": item["language"],
            **transcript_metrics(item["reference"], predictions[item["id"]]),
        }
        for item in fixtures["cases"]
        if item["id"] in predictions
    ]
    print(json.dumps({"evaluation": "synthetic_contract_only", "results": results}))


if __name__ == "__main__":
    main()
