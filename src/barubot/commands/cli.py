"""手元のコマンド `barubot` の入口。"""

from typing import Annotated

import typer

from barubot import __version__
from barubot.commands import check, deploy, importing, init, learn, ops, summary, x_setup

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
app.command("init")(init.init)
app.command("categories")(init.categories)
app.command("check")(check.check)
app.command("learn")(learn.learn)
app.command("add-situations")(learn.add_situations)
app.add_typer(summary.app, name="summary")
app.command("summary-rate")(summary.summary_rate)
app.command("stop")(ops.stop)
app.command("resume")(ops.resume)
app.command("unblock")(ops.unblock)
app.command("status")(ops.status)
app.command("x-login")(x_setup.x_login)
app.command("x-webhook")(x_setup.x_webhook)
app.command("deploy")(deploy.deploy)
