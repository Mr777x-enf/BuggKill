"""Publish measured outputs without repeating retrieval or Gemini calls."""
import json
from pathlib import Path
from collections import defaultdict
from langsmith import Client
from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE.parent / ".env")


def publish(client, name, rows):
    dataset_name = "BuggKill-" + name
    dataset = (client.read_dataset(dataset_name=dataset_name)
               if client.has_dataset(dataset_name=dataset_name)
               else client.create_dataset(dataset_name))
    previous = {e.inputs["id"]: e for e in client.list_examples(dataset_id=dataset.id)}
    outputs = {}
    for row in rows:
        case = row["case"]
        inputs = {k: case[k] for k in ("id", "question", "repository_id", "commit_sha")}
        reference = {k: v for k, v in case.items() if k not in inputs}
        old = previous.get(case["id"])
        if not old:
            client.create_example(dataset_id=dataset.id, inputs=inputs, outputs=reference)
        elif old.inputs != inputs or old.outputs != reference:
            client.update_example(old.id, inputs=inputs, outputs=reference)
        outputs[case["id"]] = row

    examples = [e for e in client.list_examples(dataset_id=dataset.id) if e.inputs["id"] in outputs]
    if len(examples) != len(rows):
        raise RuntimeError("Dataset sync incomplete")

    def replay(inputs):
        row = outputs[inputs["id"]]
        return {k: row[k] for k in ("response", "files", "retrieved_contexts")}

    def metrics(inputs, outputs):
        return {"results": [{"key": key, "score": value}
                            for key, value in scores[inputs["id"]].items()]}

    scores = {key: row["scores"] for key, row in outputs.items()}
    experiment = client.evaluate(replay, data=examples, evaluators=[metrics],
                                 experiment_prefix="hybrid-replay-" + name)
    print(name, experiment.experiment_id, flush=True)
    return str(experiment.experiment_id)


if __name__ == "__main__":
    client = Client()
    groups = defaultdict(list)
    for row in json.loads((HERE / "repos-results.json").read_text())["results"]:
        groups[row["case"]["repository_id"].removeprefix("eval:")].append(row)
    for name, rows in groups.items():
        publish(client, name, rows)
