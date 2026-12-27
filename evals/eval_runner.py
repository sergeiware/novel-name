"""Run the same deterministic cases from a source checkout or installed environment."""

from naming_engine.cli import cmd_eval_suite

if __name__ == "__main__":
    import typer

    typer.run(cmd_eval_suite)
