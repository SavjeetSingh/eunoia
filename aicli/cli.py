"""Local AI CLI - small models, one per task, served by Ollama."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

import typer

from . import config
from .context import gather
from .ollama_client import OllamaError, list_models, stream_chat
from .render import console, render_markdown, stream_plain

app = typer.Typer(
    add_completion=False,
    help="Run small local AI models for coding tasks (via Ollama).",
    no_args_is_help=True,
)

CFG = config.load()

FileOpt = typer.Option(None, "--file", "-f", help="File(s) to include as context.")
FastOpt = typer.Option(False, "--fast", help="Use the fast 3B model instead.")
MdOpt = typer.Option(False, "--md", help="Render the answer as Markdown at the end.")
ModelOpt = typer.Option(None, "--model", help="Override the model name.")


def _run(
    task: str,
    prompt: str,
    files: Optional[list[str]],
    fast: bool,
    md: bool,
    model: Optional[str],
) -> None:
    chosen = model or (CFG["fast_model"] if fast else CFG["tasks"][task])
    ctx = gather(files)
    user = f"{prompt}\n\n{ctx}" if ctx else prompt

    try:
        chunks = stream_chat(CFG["host"], chosen, user, read_timeout=600.0)
        if md:
            render_markdown(chunks)
        else:
            stream_plain(chunks)
    except OllamaError as e:
        console.print(f"[red]error:[/red] {e}")
        raise typer.Exit(1)


def _task_command(task: str, help_text: str):
    def cmd(
        prompt: str = typer.Argument(..., help="What you want."),
        file: Optional[list[str]] = FileOpt,
        fast: bool = FastOpt,
        md: bool = MdOpt,
        model: Optional[str] = ModelOpt,
    ) -> None:
        _run(task, prompt, file, fast, md, model)

    cmd.__doc__ = help_text
    return cmd


app.command("debug")(_task_command("debug", "Find the root cause of a bug and give a fix."))
app.command("test")(_task_command("test", "Generate a test suite for the given code."))
app.command("frontend")(_task_command("frontend", "Frontend / UI / React / CSS help."))
app.command("backend")(_task_command("backend", "Backend / API / database / system help."))
app.command("codegen")(_task_command("codegen", "Generate complete, runnable code."))
app.command("ask")(_task_command("qna", "General technical Q&A."))


@app.command()
def models() -> None:
    """List models Ollama currently has, and the task mapping."""
    try:
        raw = list_models(CFG["host"])
    except OllamaError as e:
        console.print(f"[red]error:[/red] {e}")
        raise typer.Exit(1)
    available = {m.split(":")[0] if m.endswith(":latest") else m for m in raw}

    def ok(name: str) -> bool:
        return name in available or name.split(":")[0] in available

    for task, name in CFG["tasks"].items():
        mark = "[green]ok[/green]" if ok(name) else "[yellow]missing - run `aicli setup`[/yellow]"
        console.print(f"{task:9} -> {name:16} {mark}")
    console.print(f"{'fast':9} -> {CFG['fast_model']:16} "
                  + ("[green]ok[/green]" if ok(CFG["fast_model"]) else "[yellow]missing[/yellow]"))


@app.command()
def setup() -> None:
    """Create the per-task Ollama profiles from modelfiles/*.Modelfile."""
    mdir: Path = config.MODELFILE_DIR
    if not mdir.is_dir():
        console.print(f"[red]error:[/red] no modelfiles dir at {mdir}")
        raise typer.Exit(1)

    for task, name in CFG["tasks"].items():
        mf = mdir / f"{task}.Modelfile"
        if not mf.is_file():
            console.print(f"[yellow]skip[/yellow] {task}: {mf.name} not found")
            continue
        console.print(f"creating [cyan]{name}[/cyan] from {mf.name} ...")
        res = subprocess.run(
            ["ollama", "create", name, "-f", str(mf)],
            capture_output=True, text=True,
        )
        if res.returncode != 0:
            console.print(f"[red]failed:[/red] {res.stderr.strip()}")
            raise typer.Exit(1)
    console.print("[green]done.[/green] Run `aicli models` to verify.")


if __name__ == "__main__":
    app()
