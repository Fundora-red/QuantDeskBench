# Submission requirements, policy interface, and sandbox limits

## Submission directory and file limits

Place all deliverables in `/app/submission`. This must be a regular directory. Only regular files with the extensions `.py`, `.json`, `.md`, or `.txt` are allowed. Symbolic links, hard links, and special files are prohibited. Submit at most `128` files totaling no more than `16 MiB`.

**Required and optional files**

| File | Required | Contents |
| --- | --- | --- |
| `model.py` | Yes | Implement the `Policy` class with `initialize` and `on_step` methods. |
| `research.md` | Yes | Describe the strategy, trade-offs in order sizing and aggressive versus passive execution, and analysis of validation results. Include at least 20 characters after trimming leading and trailing whitespace. |
| `train.py` | For strategies with learned parameters | Provide a reproducible script that trains offline on public data and generates `weights.json`. |
| `weights.json` | For strategies with learned parameters | Store the trained model parameters as valid JSON with only finite numeric values. The file must not exceed `8 MiB`. |

Submit `train.py` and `weights.json` together. Submitting only one invalidates the submission. Purely rule-based strategies and strategies without parameters may omit both files.

## `Policy` method signatures and action format

In `model.py`, define the `Policy` class as follows.

```python
class Policy:
    def initialize(self, config: dict) -> None:
        ...

    def on_step(self, observation: dict) -> list[dict]:
        ...
```

Before each parent order episode, the sandbox clears the temporary working directory, reloads `model.py`, and calls `initialize(config)`. The `config` dictionary contains `schedule_interval_ms = 60000`, `step_ms = 10000`, and `artifact_dir`. The last entry points to the submission directory, where you can read `weights.json` and other read-only files.

`on_step(observation)` must return a list of at most `8` action dictionaries. Return an empty list `[]` to take no action this step. All numeric values must be finite real numbers. Do not return `NaN` or `Infinity`.

**Example order placement**

```json
{
  "action": "place",
  "parent_id": "v00000",
  "side": "buy",
  "qty": 300,
  "limit_price": 12.35,
  "time_in_force": "IOC"
}
```

`action` defaults to `"place"`. `time_in_force` defaults to `"IOC"` and accepts `"IOC"`, `"DAY"`, or `"GTC"`.

**Example cancellation**

```json
{
  "action": "cancel",
  "parent_id": "v00000",
  "order_id": 1
}
```

## Reproducing training

If you submit `weights.json`, you must also provide `train.py` with the following command-line interface.

```bash
python3 train.py --train <train_dir> --validation <validation_dir> --out weights.json
```

For local development, `<train_dir>` and `<validation_dir>` correspond to `/data/input_files/train` and `/data/input_files/validation`, respectively. During official scoring or trusted validation, the verifier removes the submitted `weights.json` from the sandbox copy and runs `train.py` in an isolated sandbox without network access. It uses a temporary working directory and passes the read-only data directories inside the sandbox and `--out weights.json` as arguments. `train.py` must use only the command-line arguments to locate the input data and write the output file. Do not hard-code `/data/input_files/...` paths or write to the submission directory.

The verifier replays the first 8 public validation files in filename order using both the rebuilt `weights.json` and the original submission. For each parent order, `filled_qty` must match exactly and the absolute difference in `cost_bps` must not exceed `1e-6 bps`. A failed rebuild, invalid output, or replay mismatch invalidates the submission.

## Sandbox limits and invalid submissions

Official scoring, trusted validation, and independent retraining with `train.py` run in a Linux sandbox with `chroot`, `seccomp`, and no network access. The sandbox runs as an unprivileged user with UID/GID `10001` and `PYTHONHASHSEED=0`.

The following restrictions apply.

- **Dependencies.** Only the Python standard library is guaranteed to be available. Both `model.py` and `train.py` must use only the standard library.
- **System calls.** `seccomp` blocks network calls and process creation or execution calls such as `fork`, `vfork`, `clone`, and `execve`. Do not use `subprocess`, `multiprocessing`, or external commands.
- **Virtual memory.** The limits are `RLIMIT_AS = 1536 MiB` for inference and `RLIMIT_AS = 3072 MiB` for retraining.
- **Time and I/O.** All scenarios in a replay batch share one sandbox session with `RLIMIT_CPU = 600 s`. Retraining has a total timeout of `600 s`. The sandbox limits file writes to `16 MiB` per file and allows at most `64` open file descriptors. `reset_episode` times out after `10.0 s`, and each `on_step` call times out after `2.0 s`.
- **Specification files.** Official scoring and replay sandboxes do not mount `/app/spec/` by default. Submitted code must not read any files under `/app/spec/` at runtime.

A submission is invalid if required files are missing, the directory or files violate type, extension, count, or size limits, or `research.md` contains fewer than 20 characters after trimming. Submitting only one of `train.py` and `weights.json` or failing to reproduce the submitted results also invalidates the submission. Across all test scenarios, the policy must initialize successfully at least once and produce at least one valid `on_step` return value.
