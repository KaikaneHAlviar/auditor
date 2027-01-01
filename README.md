# Auditor

**A local model reviews the pull requests that Claude Code opens, so that overnight work can continue without you.**

It runs the tests in a sandbox, reads the change, comments on GitHub, and then approves, requests changes or leaves the decision to you. It cannot merge. Nothing leaves your computer except the review itself.

![How one review works: sandboxed tests, a local model, GitHub checks, then fixed rules that decide.](docs/images/workflow.svg)

## See it work

These are three real reviews of a [small demo project](demo/make_demo.py), run on a laptop with Qwen3.5 9B. Each pull request adds discounts to a shop. The stated rule is that **shipping is free when the amount after the discount is at least 50.00**.

### 1. A defect that every test misses

The code checks the limit before it subtracts the discount:

```python
subtotal = sum(prices)
shipping = 0 if subtotal >= FREE_SHIPPING_FROM else SHIPPING
return subtotal - discount + shipping
```

All three tests pass. The model finds the mistake, proves it with numbers, and the auditor requests changes.

![The auditor requests changes: free shipping is granted on the amount before the discount.](docs/images/hidden-defect.svg)

On GitHub, the finding appears as a comment on that line.

### 2. A change that breaks a test

Here `>=` became `>`. The sandbox catches it in four seconds, so the model is never loaded.

![The auditor requests changes because one test fails that passed before.](docs/images/broken-test.svg)

### 3. A correct change

Nothing is wrong, yet the auditor does not approve. This small model caught 75% of the defects in calibration and the bar is 80%, so **it has not earned the right to approve**. A model that passes calibration would approve this change.

![The auditor leaves a correct change to the owner because the model has not passed calibration.](docs/images/correct.svg)

To run it yourself, create the project with `python demo/make_demo.py demo-shop`, add a `[repos."demo/shop"]` section with a Python and pytest image to your config, and use the commands shown above.

## Status

| | |
| --- | --- |
| Tested | Verdict rules, the GitHub flow against a simulated server, sandbox containment, and real reviews with a local model |
| Not tested yet | Posting to the real GitHub, and Qwen4 on the workstation |

| Model | Defects caught | Correct changes blocked | May approve |
| --- | ---: | ---: | --- |
| Qwen3.5 9B, 3-bit, no thinking | 9 of 12 | 1 of 12 | No |
| Qwen4 35B-A3B, 4-bit, thinking | Not measured | Not measured | Not until it passes |

The prompts were improved once after a first run on the same cases, so the 9B score is somewhat flattering.

## Where it runs

**A terminal command on the workstation that Claude Code starts itself.** It loads the model with the `llama-server` that Unsloth installs, and stops it after each review.

| Option | Decision |
| --- | --- |
| Terminal command and `llama-server` | **Chosen.** Uses no GPU memory between reviews. Claude waits for it in the background without spending tokens. |
| Unsloth Desktop | Good for downloading models. As a service it keeps the GPU occupied and depends on an open app. |
| Always-on service | Nothing to gain. A review is only needed when Claude pushes. |
| GitHub Actions | Hosted runners cannot run this model. A self-hosted runner would let workflow files run code on your workstation. |

## What it may do

| | |
| --- | --- |
| Read and copy | Fetches the pull request into its own copy. Never touches your checkouts. |
| Run and test | Only in a container without network, host files or credentials. |
| Comment, approve, request changes | As its own GitHub App, because GitHub does not let an author approve their own pull request. |
| Merge or push | **Impossible with its token.** GitHub requires `contents: write`, and the auditor only ever asks for `read`. |

## What decides the verdict

The model only reports findings. [Fixed rules](auditor/policy.py) decide.

- **Request changes:** a test fails that did not fail on the base commit, a GitHub check fails, or the model confirms a blocking defect on a second look.
- **Approve:** tests ran without new failures, GitHub checks passed or none apply, and the model read the whole change without confirming a defect.
- **Needs the owner:** anything else. This includes workflow, dependency and agent instruction files, tests that disappeared, changes over 1,500 lines, and a fourth round.

**The model must earn approval.** `auditor calibrate` runs it on 24 labelled changes. It may approve only if it catches at least 80% of the defects and blocks at most 20% of the correct changes. The result belongs to one exact model, configuration and prompt. Changing any of them requires a new calibration.

## Set up the workstation

You need Windows 11, Python 3.12 or later, [uv](https://docs.astral.sh/uv/), Git for Windows, Unsloth, and WSL containers (`wslc`) or Docker.

1. **Install.** A normal install, not an editable one, so that changes to a checkout do not change the running auditor.

   ```powershell
   uv tool install git+https://github.com/KaikaneHAlviar/auditor
   ```

2. **Download the model**, about 37 GB. The second file stays on the SSD.

   ```powershell
   uvx hf download unsloth/Qwen4-35B-A3B-GGUF --include "UD-Q4_K_XL/*" --local-dir "$HOME\models\Qwen4-35B-A3B-GGUF"
   ```

3. **Create the GitHub App** with [this prefilled form](https://github.com/settings/apps/new?name=my-local-auditor&url=https%3A%2F%2Fgithub.com%2FKaikaneHAlviar%2Fauditor&webhook_active=false&public=false&contents=read&pull_requests=write&checks=read). The name must be unique on GitHub. Generate a private key, save it as `~/.auditor/app.pem`, and install the App on the repositories to review.

4. **Build a container image** that holds Python, Git if the tests need it, and the project's dependencies. Packages are installed now because test runs have no network.

5. **Configure.** Copy [examples/workstation.toml](examples/workstation.toml) to `~/.auditor/config.toml`. Fill in the App ID, the repository and the image.

6. **Check and calibrate.**

   ```powershell
   auditor doctor
   ```

   ```powershell
   auditor calibrate
   ```

7. **Tell Claude.** Add [these instructions](docs/CLAUDE_INSTRUCTIONS.md) to the `CLAUDE.md` of each reviewed repository. Start with `auditor review OWNER/REPO#N --dry-run`, which does everything except post.

## Everyday use

| Command | Purpose |
| --- | --- |
| `auditor review OWNER/REPO#N` | Review and post |
| `auditor local PATH BASE HEAD --repo OWNER/REPO` | Review two local commits. Posts nothing. |
| `auditor pause`, `auditor resume` | Stop all reviews, including one that is about to post |

Exit codes: **0** approved, **10** changes requested, **20** needs the owner, **30** could not review.

`~/.auditor/ledger.jsonl` has one line per verdict with the commit, reasons, model and image. `~/.auditor/runs` keeps the prompts, answers, discarded findings and test output for each review. Nothing is deleted automatically.

## Limits

- **Approval is not proof.** Calibration uses 24 small Python changes. It shows whether a model is fit to start, not how it performs on your code. Spot-check approvals against the ledger.
- **The tests report on themselves.** Code under test could print false results. The sandbox protects your computer, not the honesty of a hostile pull request. Pull requests from forks are refused.
- **Claude and the auditor share your Windows account.** Claude could read the App's key or change the config. The instructions forbid it and a permission rule helps, but only a separate Windows account would enforce it. The key still cannot merge.
- **GitHub may not enforce the verdict.** On some plans, private repositories have no branch protection. Without it the verdict informs your merge but does not block it.
- **Use mains power.** The auditor asks Windows to stay awake during a review. A laptop on battery can sleep anyway. In testing, a review paused for half an hour this way and then finished normally.
- **Test comparison reads `pytest -v`.** Other commands work by exit code only. The image needs Python in any case.

## Development

No runtime dependencies. The tests need `pytest`.

```powershell
python -m pytest -q
```

Set `AUDITOR_TEST_IMAGE` to a local image with pytest to include the containment checks.

## License

[MIT](LICENSE)
