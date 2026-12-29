# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Subprocess entry point: `python -m app.agents.eval_worker <job.json> <result.json>`.

Records an evaluation in MLflow with `mlflow.genai.evaluate`. The rows already carry the answers and the judge's scores (the API process asks the judge
through the AI gateway row by row so progress is live); here custom scorers hand those scores to MLflow, which creates the evaluation run, one trace per
row with its feedback, and the results table the Experiments page shows. A subprocess keeps MLflow's global state out of the API process.
Every text cell of a row (question, answer, expected answer, rubric, rationale) arrives already sealed by the API process: this process never sees prompts or
answers in clear and holds no keys.
"""
import json
import os
import sys

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

import mlflow  # noqa: E402
import pandas as pd  # noqa: E402
from mlflow.entities import Feedback  # noqa: E402
from mlflow.genai.scorers import scorer  # noqa: E402


def main(job_path: str, result_path: str) -> None:
    job = json.load(open(job_path))
    mlflow.set_tracking_uri(job["tracking_uri"])
    mlflow.set_experiment(job["experiment"])
    scores = {r["row_id"]: r for r in job["rows"]}

    @scorer
    def correctness(inputs, outputs, expectations):
        r = scores[inputs["row_id"]]
        return [Feedback(name="correctness", value=r["score"], rationale=r["rationale"]), Feedback(name="passed", value=bool(r["passed"]), rationale=f"Score {r['score']} of 5")]

    data = [{"inputs": {"question": r["input"], "row_id": r["row_id"]}, "outputs": r["output"], "expectations": {k: v for k, v in (("expected_response", r["expected"]), ("rubric", r["rubric"])) if v}}
            for r in job["rows"]]
    with mlflow.start_run(run_name=job["run_name"]) as run:
        mlflow.log_params(job["params"])
        mlflow.set_tags(job["tags"])
        if data:
            mlflow.genai.evaluate(data=data, scorers=[correctness])
            # The Experiments > Evaluation tab reads this table next to the run's traces.
            mlflow.log_table(pd.DataFrame([{"inputs": r["table"]["input"], "expected": r["table"]["expected"], "outputs": r["table"]["output"], "score": r["score"], "passed": bool(r["passed"]),
                                            "rationale": r["table"]["rationale"]} for r in job["rows"]]), "eval_results_table.json")
        mlflow.log_metrics(job["metrics"])
        out = {"run_id": run.info.run_id, "experiment_id": run.info.experiment_id}
    mlflow.flush_trace_async_logging()
    json.dump(out, open(result_path, "w"))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
