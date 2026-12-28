import asyncio
import sys
import time
from decimal import Decimal
from enum import StrEnum
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated

import psycopg
import typer

from faredesk.booking import FareFamily
from faredesk.db import check_database, get_connection
from faredesk.llm import Effort, LLMError, get_async_client, get_client, stop_warning
from faredesk.llm import ask as ask_model
from faredesk.migrations import MigrationError, discover_migrations, migrate
from faredesk.pipeline import PipelineResult
from faredesk.pipeline import propose as propose_resolution
from faredesk.pricing import get_price
from faredesk.rag.answer import DEFAULT_MODEL as POLICY_MODEL_DEFAULT
from faredesk.rag.answer import PolicyAnswer, answer_policy_question
from faredesk.rag.chunking import ChunkStrategy
from faredesk.rag.full_context import answer_full_context
from faredesk.rag.ingest import FARE_RULES_DIR, load_documents
from faredesk.rag.search import DEFAULT_K, RetrievedChunk, format_results, search_rules
from faredesk.seed import SeedError, load_bookings, upsert_bookings
from faredesk.triage.classify import PromptVersion, classify
from faredesk.triage.messages import (
    MESSAGES_PATH,
    MessageNotFoundError,
    load_message,
    load_messages,
)

app = typer.Typer()

# evals/ lives at the repository root, outside the package, like prompts/.
EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"


# Without a callback, Typer collapses a single-command app and "faredesk version" would fail.
@app.callback()
def main() -> None:
    """faredesk command line interface."""


@app.command()
def version() -> None:
    """Show the installed version."""
    typer.echo(package_version("faredesk"))


@app.command()
def db_check() -> None:
    """Show the Postgres version and whether the vector extension exists."""
    try:
        with get_connection() as connection:
            status = check_database(connection)
    except psycopg.OperationalError as error:
        typer.echo(f"Could not connect to the database: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Postgres version: {status.server_version}")
    typer.echo(f"vector extension: {'installed' if status.has_vector else 'missing'}")


@app.command()
def db_migrate() -> None:
    """Apply the SQL files in db/migrations/ that are not recorded in schema_migrations."""
    try:
        migrations = discover_migrations()
        # Autocommit: each migration runs in its own transaction and commits on its own.
        with get_connection(autocommit=True) as connection:
            applied = migrate(connection, migrations)
    except MigrationError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    for migration in applied:
        typer.echo(f"Applied {migration.path.name}")
    typer.echo(
        f"{len(applied)} migration(s) applied, {len(migrations) - len(applied)} already up to date."
    )


@app.command()
def db_seed(
    path: Annotated[Path, typer.Option(help="JSON Lines file with the bookings.")] = Path(
        "data/bookings.jsonl"
    ),
) -> None:
    """Validate the bookings in a file and insert or update them in the database."""
    try:
        bookings = load_bookings(path)
        with get_connection() as connection:
            upsert_bookings(connection, bookings)
    except SeedError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Seeded {len(bookings)} bookings from {path}.")


class IngestStrategy(StrEnum):
    """Chunk strategies the ingest command can rebuild."""

    SECTION = "section"
    FIXED = "fixed"
    ALL = "all"


def strategies_for(choice: IngestStrategy) -> list[ChunkStrategy]:
    """Expand 'all' into every chunk strategy."""
    if choice is IngestStrategy.ALL:
        return list(ChunkStrategy)
    return [ChunkStrategy(choice.value)]


@app.command()
def ingest(
    strategy: Annotated[
        IngestStrategy, typer.Option(help="Chunk strategy to rebuild.")
    ] = IngestStrategy.ALL,
    path: Annotated[Path, typer.Option(help="Folder with the markdown documents.")] = (
        FARE_RULES_DIR
    ),
) -> None:
    """Delete the chunks of a strategy, then chunk, embed and store the fare rule documents."""
    # Imported here: loading fastembed and onnxruntime slows down every other command.
    from faredesk.rag.embeddings import Embedder
    from faredesk.rag.ingest import ingest as ingest_chunks

    started = time.perf_counter()
    try:
        documents = load_documents(path)
        embedder = Embedder()
        with get_connection() as connection:
            for chunk_strategy in strategies_for(strategy):
                count = ingest_chunks(connection, embedder, documents, chunk_strategy)
                typer.echo(f"{chunk_strategy.value}: {count} chunks created.")
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"{len(documents)} documents, total time {time.perf_counter() - started:.1f} s.")


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="Question to search for in the fare rules.")],
    family: Annotated[
        FareFamily | None,
        typer.Option(help="Fare family; adds the special cases. Omit to search every chunk."),
    ] = None,
    k: Annotated[int, typer.Option(min=1, help="Number of chunks to return.")] = DEFAULT_K,
    strategy: Annotated[
        ChunkStrategy, typer.Option(help="Chunk strategy to search.")
    ] = ChunkStrategy.SECTION,
) -> None:
    """Find the fare rule chunks closest to a question and print them as a table."""
    try:
        chunks = search_rules(query, family.value if family else None, k=k, strategy=strategy.value)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    if not chunks:
        typer.echo(f"No chunks found. Has 'faredesk ingest --strategy {strategy.value}' run?")
        return
    typer.echo(format_results(chunks))


@app.command("policy-ask")
def policy_ask(
    question: Annotated[str, typer.Argument(help="Question about the fare rules.")],
    family: Annotated[
        FareFamily | None,
        typer.Option(help="Passenger's fare family; adds the special cases. Omit if unknown."),
    ] = None,
    model: Annotated[str, typer.Option(help="Model ID.")] = POLICY_MODEL_DEFAULT,
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.HIGH,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the full result, chunks included, as JSON.")
    ] = False,
) -> None:
    """Answer a question from the fare rules, citing the sections it relies on."""
    try:
        result = answer_policy_question(question, family, model=model, effort=effort)
    except (ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return
    typer.echo(result.rule_answer.answer)
    typer.echo("")
    cited = ", ".join(f"{c.doc_id} §{c.section_number}" for c in result.rule_answer.cited_sections)
    typer.echo(f"Cited: {cited or 'none'}")
    retrieved = ", ".join(f"{c.doc_id} §{c.section_number}" for c in result.chunks)
    typer.echo(f"Retrieved: {retrieved}")
    typer.echo(f"Status: {result.status.value} | found: {result.rule_answer.found}")
    if result.invalid_citations:
        invalid = ", ".join(f"{c.doc_id} §{c.section_number}" for c in result.invalid_citations)
        typer.echo(f"Warning: cited sections that were not retrieved: {invalid}", err=True)
    cost = f"${result.cost_usd:.6f}" if result.cost_usd is not None else "unknown"
    typer.echo(
        f"Input tokens: {result.input_tokens} | Output tokens: {result.output_tokens} | "
        f"Cost: {cost} | Retrieval: {result.retrieval_ms} ms | Model: {result.latency_ms} ms"
    )


@app.command("retrieval-eval")
def retrieval_eval(
    eval_set: Annotated[Path, typer.Option(help="JSON Lines file with the retrieval cases.")] = (
        Path("evals/retrieval_set.jsonl")
    ),
    path: Annotated[Path, typer.Option(help="Folder with the markdown documents.")] = (
        FARE_RULES_DIR
    ),
    results_dir: Annotated[Path, typer.Option(help="Folder for the report.")] = Path(
        "evals/results"
    ),
) -> None:
    """Measure recall@1, recall@5 and MRR of search for section/fixed chunks, with and without
    the fare family filter."""
    # The eval code is not part of the installed package; import it from the repository.
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    import retrieval_eval as evaluation

    # Imported here: loading fastembed and onnxruntime slows down every other command.
    from faredesk.rag.embeddings import Embedder

    variants = evaluation.build_variants()
    try:
        cases = evaluation.load_eval_set(eval_set)
        labels = evaluation.section_labels(load_documents(path))
        embedder = Embedder()
        with get_connection() as connection:

            def search_fn(
                query: str, family: str | None, k: int, strategy: str
            ) -> list[RetrievedChunk]:
                return search_rules(
                    query, family, k, strategy, embedder=embedder, connection=connection
                )

            def report_progress(result: evaluation.CaseResult) -> None:
                status = (
                    "out of scope"
                    if result.case.expected_key is None
                    else (f"rank {result.rank}" if result.rank else "miss")
                )
                typer.echo(f"{result.variant.label} {result.case.id}: {status}")

            results = evaluation.run_eval(cases, variants, search_fn, on_result=report_progress)
    # ValueError also covers pydantic's ValidationError for an invalid line in the eval set.
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error

    summaries = evaluation.summarize_all(variants, results, labels)
    report_path = evaluation.write_report(
        evaluation.render_markdown(summaries, results, len(cases)), results_dir
    )
    typer.echo("")
    typer.echo(report_path.read_text(encoding="utf-8"))
    typer.echo(f"Report: {report_path}")


@app.command("rag-vs-full")
def rag_vs_full(
    eval_set: Annotated[Path, typer.Option(help="JSON Lines file with the retrieval cases.")] = (
        Path("evals/retrieval_set.jsonl")
    ),
    subset: Annotated[
        Path, typer.Option(help="JSON Lines file with the ids of the cases to run.")
    ] = Path("evals/rag_vs_full_set.jsonl"),
    path: Annotated[Path, typer.Option(help="Folder with the markdown documents.")] = (
        FARE_RULES_DIR
    ),
    model: Annotated[str, typer.Option(help="Model ID.")] = POLICY_MODEL_DEFAULT,
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.HIGH,
    variant: Annotated[
        list[str] | None,
        typer.Option(
            help="Run only this variant (rag or full_context); repeat for both, the default. "
            "A single variant writes its own report instead of overwriting the comparison."
        ),
    ] = None,
    results_dir: Annotated[Path, typer.Option(help="Folder for the report.")] = Path(
        "evals/results"
    ),
) -> None:
    """Answer a fixed subset of questions with RAG and with every document in the prompt, and
    compare citations, tokens, cache reads, cost and latency."""
    # The eval code is not part of the installed package; import it from the repository.
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    import rag_vs_full as evaluation
    import retrieval_eval

    # Imported here: loading fastembed and onnxruntime slows down every other command.
    from faredesk.rag.embeddings import Embedder

    try:
        # Variant is defined in the eval module, so typer gets plain strings and they are
        # checked here; ValueError for an unknown one ends below like any bad input.
        variants = [evaluation.Variant(v) for v in variant] if variant else list(evaluation.Variant)
        entries = evaluation.load_subset(subset)
        cases = evaluation.select_cases(retrieval_eval.load_eval_set(eval_set), entries)
        documents = load_documents(path)
        get_price(model)  # Fail before any request if the cost cannot be computed.
        client = get_client()
        embedder = Embedder()
        with get_connection() as connection:

            def rag(case: retrieval_eval.RetrievalCase) -> PolicyAnswer:
                return answer_policy_question(
                    case.question,
                    case.fare_family,
                    model=model,
                    effort=effort,
                    client=client,
                    embedder=embedder,
                    connection=connection,
                )

            def full(case: retrieval_eval.RetrievalCase) -> PolicyAnswer:
                return answer_full_context(
                    case.question,
                    case.fare_family,
                    model=model,
                    effort=effort,
                    client=client,
                    documents=documents,
                )

            answerers = {evaluation.Variant.RAG: rag, evaluation.Variant.FULL_CONTEXT: full}
            total = len(cases) * len(variants)
            done = 0

            def report_progress(outcome: evaluation.Outcome) -> None:
                nonlocal done
                done += 1
                answer = outcome.answer
                if answer is None:
                    status = f"error: {outcome.error}"
                else:
                    cache = answer.cache_read_input_tokens
                    status = (
                        f"{evaluation.status_label(answer)}, stop {answer.stop_reason}, "
                        f"cache read {'n/a' if cache is None else cache}"
                    )
                typer.echo(f"[{done}/{total}] {outcome.variant.value} {outcome.case.id}: {status}")

            outcomes = evaluation.run_eval(
                cases, {v: answerers[v] for v in variants}, on_outcome=report_progress
            )
    # ValueError also covers pydantic's ValidationError for a bad line or missing settings.
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error

    summaries = evaluation.summarize_all(variants, outcomes)
    stem = evaluation.output_stem(variants)
    report_path = evaluation.write_report(
        evaluation.render_markdown(summaries, cases, entries, outcomes, model, effort.value),
        stem,
        results_dir,
    )
    answers_path = evaluation.write_answers(outcomes, stem, results_dir)
    typer.echo("")
    typer.echo(report_path.read_text(encoding="utf-8"))
    typer.echo(f"Report: {report_path}")
    typer.echo(f"Answers: {answers_path}")


@app.command()
def ask(
    text: Annotated[str, typer.Argument(help="Prompt to send.")],
    model: Annotated[str, typer.Option(help="Model ID.")] = "claude-haiku-5-5",
    max_tokens: Annotated[int, typer.Option(min=1, help="Output token limit.")] = 1024,
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.LOW,
    stream: Annotated[
        bool, typer.Option("--stream", help="Print the answer as it arrives.")
    ] = False,
) -> None:
    """Ask the model a question and show token usage and cost."""
    try:
        result = ask_model(
            text,
            model=model,
            max_tokens=max_tokens,
            effort=effort,
            stream=stream,
            on_text=lambda chunk: typer.echo(chunk, nl=False),
        )
    except (ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    # A streamed answer is already on screen; only the final newline is missing.
    typer.echo("" if stream else result.text)
    warning = stop_warning(result.stop_reason)
    if warning is not None:
        typer.echo(f"Warning: {warning}", err=True)
    typer.echo(
        f"Input tokens: {result.usage.input_tokens} | "
        f"Output tokens: {result.usage.output_tokens} | "
        f"Cost: ${result.cost_usd:.6f}"
    )


@app.command()
def triage(
    message_id: Annotated[str, typer.Option("--id", help="Message id, for example msg-001.")],
    model: Annotated[str, typer.Option(help="Model ID.")] = "claude-haiku-5-5",
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.LOW,
    path: Annotated[Path, typer.Option(help="JSON Lines file with the messages.")] = MESSAGES_PATH,
    prompt_version: Annotated[
        PromptVersion, typer.Option(help="System prompt version: prompts/triage_<version>.md.")
    ] = PromptVersion.V1,
) -> None:
    """Triage one customer message and print the result as JSON."""
    try:
        message = load_message(message_id, path)
        result = classify(message, model=model, effort=effort, prompt_version=prompt_version)
    # ValueError also covers pydantic's ValidationError for an invalid line in the file.
    except (OSError, MessageNotFoundError, ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(result.model_dump_json(indent=2))


def format_amount(amount: Decimal | None, currency: str) -> str:
    """An amount with its currency; an escalated case has no amounts."""
    return "n/a" if amount is None else f"{currency} {amount:.2f}"


def format_proposal(result: PipelineResult) -> str:
    """The result of the pipeline as the text a support agent reads."""
    proposal = result.proposal
    citations = ", ".join(f"{c.doc_id} §{c.section}" for c in proposal.rule_citations)
    cost = f"${result.cost_usd:.6f}" if result.cost_usd is not None else "unknown"
    return "\n".join(
        [
            f"Type: {result.triage.triage.request_type}",
            f"Decision: {proposal.decision.value}",
            f"Refund amount: {format_amount(proposal.refund_amount, proposal.currency)}",
            f"Change fee: {format_amount(proposal.change_fee, proposal.currency)}",
            f"Citations: {citations or 'none'}",
            "",
            "Draft reply:",
            proposal.customer_reply,
            "",
            f"Turns: {result.turns}",
            f"Tools used: {', '.join(result.tools_used) or 'none'}",
            f"Total cost: {cost}",
        ]
    )


@app.command()
def propose(
    message_id: Annotated[str, typer.Option("--id", help="Message id, for example msg-001.")],
    path: Annotated[Path, typer.Option(help="JSON Lines file with the messages.")] = MESSAGES_PATH,
) -> None:
    """Triage one customer message and propose a resolution for a support agent to review."""
    try:
        result = propose_resolution(message_id, path=path)
    # ValueError also covers pydantic's ValidationError for an invalid line in the file.
    except (OSError, MessageNotFoundError, ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(format_proposal(result))
    if result.agent is not None and result.agent.failure is not None:
        typer.echo(
            f"Warning: the agent submitted no proposal ({result.agent.failure.value}); "
            "the case was escalated automatically.",
            err=True,
        )


@app.command("triage-eval")
def triage_eval(
    eval_set: Annotated[Path, typer.Option(help="JSON Lines file with id and expected_type.")] = (
        Path("evals/triage_set.jsonl")
    ),
    path: Annotated[Path, typer.Option(help="JSON Lines file with the messages.")] = MESSAGES_PATH,
    results_dir: Annotated[Path, typer.Option(help="Folder for the report and the CSV.")] = Path(
        "evals/results"
    ),
    concurrency: Annotated[
        int, typer.Option(min=1, max=5, help="Maximum requests in flight at once.")
    ] = 5,
) -> None:
    """Run triage for every model, effort and prompt version and report accuracy, cost and
    latency."""
    # The eval code is not part of the installed package; import it from the repository.
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    import triage_eval as evaluation

    try:
        pairs = evaluation.pair_cases(evaluation.load_eval_set(eval_set), load_messages(path))
        client = get_async_client()
    # ValueError also covers pydantic's ValidationError and EvalSetError.
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error

    combinations = evaluation.build_combinations()
    total = len(pairs) * len(combinations)
    done = 0

    def report_progress(prediction: evaluation.Prediction) -> None:
        nonlocal done
        done += 1
        status = "ok" if prediction.correct else prediction.failure or "wrong"
        combo = prediction.combination
        typer.echo(
            f"[{done}/{total}] {combo.model} {combo.effort.value} {combo.prompt_version.value} "
            f"{prediction.message_id}: {status}"
        )

    async def run() -> list[evaluation.Prediction]:
        async with client:
            return await evaluation.run_eval(
                client, pairs, combinations, concurrency, on_prediction=report_progress
            )

    predictions = asyncio.run(run())
    summaries = evaluation.summarize_all(combinations, predictions)
    report_path, predictions_path = evaluation.write_results(
        summaries, predictions, len(pairs), results_dir
    )
    typer.echo("")
    typer.echo(report_path.read_text(encoding="utf-8"))
    typer.echo(f"Report: {report_path}")
    typer.echo(f"Predictions: {predictions_path}")


@app.command("workflow-vs-agent")
def workflow_vs_agent(
    eval_set: Annotated[
        Path, typer.Option(help="JSON Lines file with the message ids and expected outcomes.")
    ] = Path("evals/workflow_vs_agent_set.jsonl"),
    path: Annotated[Path, typer.Option(help="JSON Lines file with the messages.")] = MESSAGES_PATH,
    results_dir: Annotated[Path, typer.Option(help="Folder for the report and the CSV.")] = Path(
        "evals/results"
    ),
    report_only: Annotated[
        bool,
        typer.Option(
            "--report-only",
            help="Build the report again from the CSV, manual review included. No requests.",
        ),
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Run even if it overwrites a manual review.")
    ] = False,
) -> None:
    """Resolve a few messages with the fixed workflow and with the agent, and compare correct
    decisions, cost, latency and model calls."""
    # The eval code is not part of the installed package; import it from the repository.
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    import workflow_vs_agent as evaluation
    from faredesk.agent.fixed_workflow import run_fixed
    from faredesk.agent.loop import EFFORT, MODEL, run_agent
    from faredesk.agent.tools import ToolName, ToolRegistry, database_dependencies
    from faredesk.pipeline import TRIAGE_EFFORT, TRIAGE_MODEL, TRIAGE_PROMPT_VERSION

    csv_path = results_dir / evaluation.CSV_FILENAME

    def report_progress(row: evaluation.Row) -> None:
        status = row.error or ("match" if row.decision_matches else "no match")
        cost = evaluation.format_cost(row.cost_usd)
        typer.echo(f"{row.message_id} {row.variant.value}: {status}, {cost}")

    try:
        cases = evaluation.load_cases(eval_set)
        if report_only:
            rows = evaluation.read_csv(csv_path)
        else:
            if not force and evaluation.has_manual_review(csv_path):
                raise ValueError(f"{csv_path} has a manual review; use --force to overwrite it.")
            pairs = evaluation.pair_messages(cases, load_messages(path))
            client = get_client()

            # Imported here: loading fastembed and onnxruntime slows down every other command.
            from faredesk.rag.embeddings import Embedder

            with get_connection(autocommit=True) as connection:
                registry = ToolRegistry(database_dependencies(connection, Embedder()))
                # Warm up the search, so the first message does not pay for it. It also fails
                # here, before any request, if the rules are not indexed.
                warm_up = registry.execute(
                    ToolName.SEARCH_FARE_RULES.value, {"question": "refund", "fare_family": None}
                )
                if warm_up.is_error:
                    raise ValueError("The fare rules are not indexed. Run 'faredesk ingest'.")
                triages = {
                    message.id: classify(
                        message,
                        model=TRIAGE_MODEL,
                        effort=TRIAGE_EFFORT,
                        client=client,
                        prompt_version=TRIAGE_PROMPT_VERSION,
                    )
                    for _, message in pairs
                }
                runners: dict[evaluation.Variant, evaluation.RunFn] = {
                    evaluation.Variant.FIXED: lambda message, triage: run_fixed(
                        message, triage, client=client, registry=registry
                    ),
                    evaluation.Variant.AGENT: lambda message, triage: run_agent(
                        message, triage, client=client, registry=registry
                    ),
                }
                rows = evaluation.run_eval(pairs, triages, runners, on_row=report_progress)
            evaluation.write_csv(rows, csv_path)
    # ValueError also covers pydantic's ValidationError for a bad line or missing settings.
    except (OSError, ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error

    reasons = {case.id: case.reason for case in cases}
    report_path = evaluation.write_report(
        evaluation.render_markdown(rows, reasons, MODEL, EFFORT.value), results_dir
    )
    typer.echo("")
    typer.echo(report_path.read_text(encoding="utf-8"))
    typer.echo(f"Report: {report_path}")
    typer.echo(f"Manual review: fill in manual_correct and manual_notes in {csv_path}")
