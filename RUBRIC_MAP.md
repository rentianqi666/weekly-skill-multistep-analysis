# Scoring map — where each rubric item is answered

Every row points at a file in this submission that a reviewer can open. Rows
marked **platform** are decided by the organiser's fixed comparison and are not
claimed here; the submission only supplies the mechanism that makes the
comparison possible.

## 实际效果 — 40 分

| scoring point | how it is answered | evidence |
|-|-|-|
| 任务完成度 15 — 导入→清洗→分析→可视化→报告真的在同一环境里串通 | One command runs all five stages against the same cleaned rows; the report is rendered from the same dict that fills `result.json`, so stage 5 cannot drift from stages 2–4 | `scripts/analyze.py` (`build_ctx`, `render_report`), `examples/example_output/report.md`, `examples/example_output/result.json` |
| 结果正确性 15 — 数值、统计口径、图形算对，处理规则与实际执行一致 | Distributions validated against published critical values (36 checks, 1e-8); identities (Welch ANOVA ≡ Welch t², ANOVA ≡ pooled t²); histogram bar counts sum to n; rules in `rules.json` are the ones the ledger shows executing | `scripts/verify_distributions.py`, `evidence/rules.json`, `evidence/cleaning_ledger.json`, `examples/example_output/figures/` |
| 结果完整性 5 — 题目要求的字段、检查点、产物是否覆盖 | Contract discovery covers four declaration shapes and fills every field; six artefact families always written; 11 QA checks | `docs/CONTRACT.md` §1, `result.json.contract`, `result.json.qa_checks` |
| 结果可核验性 5 — 证据链完整到可以重跑 | sha256 of input, script and every output; the exact script is copied into the output; ledger gives rows before/after per rule; scipy cross-check file states its own availability | `evidence/run_manifest.json`, `evidence/scipy_crosscheck.json`, `code/analyze.py` |

## 使用增益 — 25 分

| scoring point | how it is answered | evidence |
|-|-|-|
| 质量增益 15 — 同输入同权限下，加载作品后分析质量稳定提升 | **platform**: the organiser runs the fixed cases with and without the skill. What the submission guarantees is that the with-skill path always produces the audited artefact set, while an unaided answer varies. The mechanical difference is measured and reproducible | `scripts/baseline_compare.py`, `examples/baseline_comparison.json` (labelled as artefact-level, not a score) |
| 效率增益 5 — 减少人工改代码、补字段、重跑 | One command, standard library only, no install step, deterministic, sub-second on the example; the agent spends 1–2 tool calls and reads a few-hundred-byte summary instead of the full result | `SKILL.md` "Run this first", `examples/example_output/evidence/run_manifest.json` (`duration_seconds`) |
| 增益可验证性 5 — 用公平对照证明改善 | The comparison runs both paths on the same file in one process and states its own caveat; it invents no token counts, timings or scores | `scripts/baseline_compare.py`, `examples/baseline_comparison.json` |

## 创新增益 — 15 分

| scoring point | how it is answered | evidence |
|-|-|-|
| 新增能力 5 — 基础 Agent 难以稳定实现的能力 | Contract-adaptive result assembly: the required output fields are unknown at authoring time, so they are discovered from the case in four possible shapes and answered semantically, with a `fallback_used` list when a name carries no meaning. Plus dependency-free statistics and a dependency-free chart writer | `discover_contract` / `field_names_from_contract` / `value_for` in `scripts/analyze.py`, `docs/CONTRACT.md` §1 |
| 方法改进 5 — 编排、检查点、失败回退 | Plan is derived from the request text and printed with a reason per step; test family is chosen from recorded assumption checks and the post-hoc test is kept in the same family; Holm is applied twice; outliers flagged not deleted; missing counted not imputed; every failure mode yields a status plus a reason instead of a silent zero | `docs/METHODS.md`, `evidence/plan.json`, `result.json.cleaning.ledger` |
| 创新证据 5 — 证明创新点的边界和价值 | Each mechanism is checked by a behavioural test (empty table, missing file, singleton group, constant column, GBK, SQLite, repeat-run byte identity), and its failure path is documented rather than assumed | `scripts/selftest.py` (40 checks), `docs/LIMITATIONS.md` |

## 可靠体验 — 10 分

| scoring point | how it is answered | evidence |
|-|-|-|
| 调用与易用性 3 — 正确触发、能按说明跑完 | Frontmatter description lists the trigger phrases; SKILL.md gives one command and a four-step follow-up; the summary printed to stdout is deliberately small | `SKILL.md` |
| 运行稳定性 4 — 不同数据形态、规模、重复运行 | 40 behavioural checks: ordinary CSV, SQLite, embedded rows, GBK, text-only, empty, missing, dirty; two runs byte-identical (result and figures); runs with an empty `PYTHONPATH` | `scripts/selftest.py` |
| 异常处理 3 — 空表、列缺失、类型不符、除零、编码错误、连接失败、权限 | Documented table of failure modes in SKILL.md, each mapping to an implemented branch; the pipeline always writes `result.json`, even when it fails | `SKILL.md` "Failure handling", `docs/CONTRACT.md` §2 (`status`, `status_reason`) |

## 生态贡献 — 10 分

| scoring point | how it is answered | evidence |
|-|-|-|
| 文档完整性 3 — 使用说明、字段字典、依赖、示例、边界、维护 | Five documents plus a changelog; the field dictionary is normative and matches the code; the worked example ships its inputs, command and outputs | `README.md`, `docs/CONTRACT.md`, `docs/METHODS.md`, `docs/LIMITATIONS.md`, `CHANGELOG.md`, `examples/` |
| 资源可复用性 4 — 脚本、样例、字典、评分表可直接部署复跑 | No private files, no absolute paths, no network; the skill directory is portable as-is; the example regenerates deterministically from `examples/make_example.py` | `examples/make_example.py`, `scripts/analyze.py` header, `README.md` "Install" |
| 分享推广价值 3 — 可迁移的分析流程、真实应用价值 | The pipeline is subject-agnostic: any two-column-to-many-column research table with numeric and categorical fields goes through the same path; the methodological choices (Welch by default, flag don't delete, count don't impute) transfer to any lab | `docs/METHODS.md`, `docs/LIMITATIONS.md` |

## GitHub 公开链接 — 加 5 分

`GITHUB_URL.txt` in the package root; the repository is public and the link opens
without a GitHub login.

## What this map deliberately does not claim

- No benchmark score, reward, token count or timing for a baseline agent is
  reported here. Those are the organiser's to measure.
- No number in this submission comes from an official case. The worked example is
  synthetic and is labelled as such in `examples/README.md`, in its `case_id`
  (`example-concrete-mix`) and in its title field.
- Where a heuristic could be wrong (group column, target column), the reason is
  written into the result and repeated in `docs/LIMITATIONS.md`.
