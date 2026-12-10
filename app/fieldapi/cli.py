import click

from app.fieldapi.command import FieldAPICommand
from app.lib import commands


@click.command(short_help=FieldAPICommand.help())
def main() -> None:
    commands.run(FieldAPICommand())
