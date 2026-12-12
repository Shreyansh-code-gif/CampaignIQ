# Usage report — submitted output.csv generation

## Run identity

- Input: `dataset/marketing_requests.csv` (500 scored requests)
- Evidence: supplied SQLite databases under `dataset/`
- Command: `python code/main.py --input dataset/marketing_requests.csv --dataset dataset --output output.csv`
- Runtime: Python 3.13.5
- Measured wall-clock time: 1.53 seconds
- Measured maximum resident set size: 102,304 KB
- Output records: 500
- Output size: 1,854,970 bytes
- SHA-256: `1672692fc8cf355612b54c5031110e11d6e10781bf3c1029850e434a66a9e64a`

## Model and API usage

- LLM/model calls: 0
- Input tokens: 0
- Output tokens: 0
- Model/API cost: USD 0.00
- External network/API calls: 0

The solution is a deterministic Python/SQLite engine. No language model or paid API was invoked during the run, so model token usage and model/API cost are zero. Token usage is not applicable beyond that because no model request was made.

## Reproducibility

Given identical request CSV and SQLite evidence files, the engine uses deterministic selection and ordering rules. The final CSV was produced directly by the engine; no rows were hand-edited or patched. The independent evaluator was then run against that exact file.
