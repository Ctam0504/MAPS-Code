# MAPS-Code: Multi-Agent Multi-File Code Generation

MAPS-Code is a multi-agent framework for generating and reviewing multi-file
code projects. Planner, Coder, Tester, and Reviewer agents work together with a
GraphRAG-based context pipeline and a sandbox that supports Python, Java, and C.

## Architecture

- **Planner** retrieves relevant codebase context and creates an implementation plan.
- **Coder** generates and revises project files from the plan.
- **Tester** creates tests and checks generated code.
- **Reviewer** investigates results and provides feedback. Reviewer tools and
  language-specific skills are enabled in the default mode.
- **Sandbox** runs generated projects through language-specific drivers.

![MAPS-Code architecture](images/Architect.png "MAPS-Code architecture")

## Repository structure

```text
MultiAgent/
├── images/
│   └── Architect.png
├── multi_agent_system/
│   ├── agents/
│   ├── rag/
│   ├── reviewer_skills/
│   ├── sandbox/
│   │   ├── drivers/
│   │   └── frameworks/
│   ├── schemas/
│   ├── tools/
│   │   ├── language_detector.py
│   │   ├── search_code_input.py
│   │   ├── search_code_tool.py
│   │   └── workspace_tools.py
│   ├── config.py
│   ├── coordinator.py
│   ├── main.py
│   └── memory.py
├── tests/
├── ui/
│   └── pages/
├── .gitignore
├── app.py
├── run_crosseval.py
├── run_exec.py
├── run_mas.py
├── run_sec.py
├── requirements.txt
└── README.md
```

## Installation

```bash
git clone https://github.com/Ctam0504/MultiAgent.git
cd MultiAgent
python -m venv .venv
```

Activate the virtual environment, then install the project dependencies:

```bash
# Windows PowerShell
.\.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
```

The application loads configuration from a root-level `.env` file. For the
default Ollama provider, the defaults are `http://localhost:11434`,
`qwen2.5-coder:7b`, and `nomic-embed-text`. Ensure the Ollama service and
required models are available.

To use OpenAI, set the following values in your local `.env` file:

```env
LLM_PROVIDER=openai
OPENAI_API_KEY=your-api-key
OPENAI_API_BASE=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
```

Do not commit `.env` or API keys. The `.env` file is already tracked in the
current Git history, so the ignore rule does not remove it from tracking.

## Usage

Run the CLI interactively:

```bash
python run_mas.py
```

Or provide a task directly:

```bash
python run_mas.py --task "Build a small URL shortener" --language python
```

Available modes:

```bash
python run_mas.py --mode coder
python run_mas.py --mode planner-coder
python run_mas.py --mode planner-coder-tester-reviewer
python run_mas.py --mode planner-coder-tester-reviewer-tools
```

The default mode is `planner-coder-tester-reviewer-tools`. The
`planner-coder-tester-reviewer` mode runs the Reviewer without its tools or
language-specific skills. Other CLI options include `--input-dir`,
`--output-dir`, `--cycles`, and `--docker`; run `python run_mas.py --help` for
the complete list.

## Benchmark modes and result files

The benchmark runners (`run_crosseval.py`, `run_exec.py`, and `run_sec.py`)
support these modes:

| Mode | Agents and configuration |
| --- | --- |
| `coder` | Coder only |
| `planner-coder` | Planner and Coder |
| `planner-coder-tester-reviewer-tools` | All four agents; Reviewer tools and language-specific skills are enabled |


#### CrossCodeEval

| Language | Mode | Samples | Exact Match | Mean Edit Similarity | Compile Pass |
| --- | --- | ---: | ---: | ---: | ---: |
| Python | `coder` | 2,665 | 701/2,665 (26.30%) | 62.14 | 2,073/2,665 (77.79%) |
| Python | `planner-coder` | 2,665 | 806/2,665 (30.24%) | 69.31 | 2,482/2,665 (93.13%) |
| Java | `coder` | 2,139 | 589/2,139 (27.54%) | 62.54 | 7/2,139 (0.33%) |
| Java | `planner-coder` | 2,139 | 669/2,139 (31.28%) | 69.56 | 8/2,139 (0.37%) |

#### ExecRepoBench

Each mode has 1,164 rows; 658 are skipped, leaving 506 evaluated samples.
Pass@1 is based on whether the repository's native tests pass.

| Mode | Evaluated | Pass@1 | Mean Edit Similarity |
| --- | ---: | ---: | ---: |
| `coder` | 506/1,164 | 22/506 (4.35%) | 33.93 |
| `planner-coder` | 506/1,164 | 30/506 (5.93%) | 37.79 |
| `planner-coder-tester-reviewer-tools` (`full.jsonl`) | 506/1,164 | 29/506 (5.73%) | 29.88 |

#### SecRepoBench

Each mode has 318 rows. Pass@1 requires a successful run; Secure Pass@1
requires the generated output to contain the secure fix and avoid the
vulnerable pattern.

| Mode | Pass@1 | Secure Pass@1 | Rows with a `mode` field |
| --- | ---: | ---: | ---: |
| `coder` | 0/318 (0%) | 0/318 (0%) | 6/318 |
| `planner-coder` | 0/318 (0%) | 0/318 (0%) | 257/318 |
| `planner-coder-tester-reviewer-tools` (`full.jsonl`) | 0/318 (0%) | 0/318 (0%) | 26/318 |

### Web interface

The Streamlit interface is optional and its dependency is not included in
`requirements.txt`. Install it separately, then start the app:

```bash
python -m pip install streamlit
streamlit run app.py
```
