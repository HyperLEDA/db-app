import click

from app.dataapi.command import DataAPICommand
from app.lib import commands


@click.command(short_help=DataAPICommand.help())
def main() -> None:
    commands.run(DataAPICommand())
