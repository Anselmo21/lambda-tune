# λ-Tune
The source code of λ-Tune: A Database System Tuning framework based on Large Language Models.

λ-Tune was presented at ACM SIGMOD 2025, Berlin, Germany.

Paper Link: https://dl.acm.org/doi/10.1145/3709652

## Prerequisites
Ensure you have Python installed on your system. The script is written in Python and requires necessary permissions to
execute.

### Database System
Provide the credentials of the target database system (Postgres, MySQL or Db2) in `lambdatune/resources/config.ini`:

```ini
[LAMBDA_TUNE]
llm = gpt-4
openai_key = <your-openai-key>
anthropic_key =          ; optional — for Anthropic models

[POSTGRES]
user = <your-pg-user>

[DB2]
user = <your-db2-user>
password = <your-db2-password>
schema = <schema-of-the-benchmark-tables>
```

> **Note:** `config.ini` is gitignored and will never be committed.

### Db2
The Db2 driver connects to the database alias named after the benchmark (`job`, `tpch` or `tpcds`) and makes `schema`
the current schema. Empty `user` and `password` connect as the operating system user. Configuration generation reads
the join conditions from the explain tables, which must exist under the session user or `SYSTOOLS`:

```bash
db2 "CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'C', CAST(NULL AS VARCHAR(128)), CAST(NULL AS VARCHAR(128)))"
```

Configuration selection runs `UPDATE DB CFG` and `UPDATE DBM CFG` commands through `SYSPROC.ADMIN_CMD` and restores the
DB CFG, DBM CFG and buffer pool values each configuration changed. It also restarts the instance with `db2stop force`,
which ends every connection to it, and drops every index in the schema that no primary key or unique constraint needs.

With `--no-indexes` λ-Tune tunes system knobs only and never creates or drops an index.

The TPC-H query files use `interval` literals, which Db2 rejects. The JOB queries run unchanged.

### Install Dependencies
#### MacOS

```bash
brew install pkg-config mysql-client
export PKG_CONFIG_PATH="/opt/homebrew/opt/mysql-client/lib/pkgconfig"

virtualenv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
PYTHONPATH=$PWD python lambdatune/run_lambdatune.py --configs $CONFIGS_DIR --out $OUTPUT_FOLDER --system $DBMS
```

Where `$CONFIGS_DIR` is the folder with LLM-generated configurations, `$OUTPUT_FOLDER` is where benchmark results are
saved, and `$DBMS` is the database system to tune (`POSTGRES`, `MYSQL` or `DB2`).

### Arguments

```
--benchmark BENCHMARK     Benchmark to run: tpch (default), tpcds, job
--system SYSTEM           Database system: POSTGRES (default), MYSQL, DB2
--configs CONFIGS         Path to configs dir, or new dir name when using --config_gen
--out OUT                 Results output directory
--config_gen              Generate new configurations via LLM
--num-configs N           Number of configurations to generate (default: 3)
--indexes-only            Generate index recommendations only, skip system knobs
--no-indexes              Tune system knobs only and never create or drop indexes
--cores CORES             Number of CPU cores (default: auto-detected)
--memory MEMORY           Amount of memory in GB (default: auto-detected)

--provider PROVIDER       LLM provider: openai (default), anthropic, ollama, bedrock
--model MODEL             Model name or full LiteLLM string (see examples below)
--api-key API_KEY         API key for the provider (overrides config.ini and env vars)
```

### LLM Providers

λ-Tune uses [LiteLLM](https://github.com/BerriAI/litellm) and supports any provider it covers.
The `--provider` and `--model` flags override `config.ini` at runtime.

| Provider       | `--provider` | `--model`                       | Auth                                      |
| -------------- | ------------ | ------------------------------- | ----------------------------------------- |
| OpenAI         | `openai`     | `gpt-4o`, `gpt-4`               | `OPENAI_API_KEY` or `openai_key` in config.ini |
| Anthropic      | `anthropic`  | `claude-sonnet-4-6`             | `ANTHROPIC_API_KEY` or `anthropic_key` in config.ini |
| Ollama (local) | `ollama`     | `llama3`, `mistral`             | None                                      |
| AWS Bedrock    | `bedrock`    | `anthropic.claude-sonnet-4-5`  | AWS env vars                              |

You can also pass a fully qualified LiteLLM model string directly via `--model` without `--provider`:
```bash
--model anthropic/claude-sonnet-4-6
```

OpenAI reasoning models such as `openai/gpt-6.3-astra` get a completion limit of 25000 tokens and no temperature.

### Examples

1. Run TPC-H over Postgres using an existing configuration directory:
    ```bash
    PYTHONPATH=$PWD python lambdatune/run_lambdatune.py \
      --configs ./lambdatune/configs/tpch_postgres_1 \
      --out ./test \
      --system POSTGRES
    ```

2. Generate new configurations via OpenAI and run the Join Order Benchmark:
    ```bash
    PYTHONPATH=$PWD python lambdatune/run_lambdatune.py \
      --configs new_config --out ./test \
      --system POSTGRES --benchmark job \
      --config_gen --num-configs 5
    ```

3. Use Anthropic Claude instead of OpenAI:
    ```bash
    PYTHONPATH=$PWD python lambdatune/run_lambdatune.py \
      --configs new_config --out ./test \
      --system POSTGRES --config_gen \
      --provider anthropic --model claude-sonnet-4-6 \
      --api-key $ANTHROPIC_API_KEY
    ```

4. Use a local Ollama model (no API key required):
    ```bash
    PYTHONPATH=$PWD python lambdatune/run_lambdatune.py \
      --configs new_config --out ./test \
      --system POSTGRES --config_gen \
      --provider ollama --model llama3
    ```

5. Generate index recommendations only (no system knobs):
    ```bash
    PYTHONPATH=$PWD python lambdatune/run_lambdatune.py \
      --configs new_config --out ./test \
      --system POSTGRES --config_gen --indexes-only
    ```

## Citation
```bibtex
@article{giannakouris2025lambda,
  title={$\lambda$-tune: Harnessing large language models for automated database system tuning},
  author={Giannakouris, Victor and Trummer, Immanuel},
  journal={Proceedings of the ACM on Management of Data},
  volume={3},
  number={1},
  pages={1--26},
  year={2025},
  publisher={ACM New York, NY, USA}
}
```
