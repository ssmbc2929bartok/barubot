"""手元のコマンド `barubot` の入口。"""

from typing import Annotated

import typer

from barubot import __version__
from barubot.commands import importing

app = typer.Typer(no_args_is_help=True)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"barubot {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="版を表示して終了する",
        ),
    ] = False,
) -> None:
    """ばるぼっとの手元のコマンド。"""


app.command("import-archive")(importing.import_archive)
app.command("upload")(importing.upload)
app.command("import-blog")(importing.import_blog)

# 要約(T07)。ほかの作業とぶつからないよう、import もここに置く
from barubot.commands import summary  # noqa: E402

app.add_typer(summary.app, name="summary")
app.command("summary-rate")(summary.summary_rate)
