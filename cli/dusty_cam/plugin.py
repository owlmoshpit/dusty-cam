"""`dusty cam ...`: the camera CLI as a plugin of the dusty core.

The core loads every entry point in the `dusty.plugins` group and calls its
`register(subparsers)`. This one adds a `cam` subcommand that takes exactly the
flags of the standalone `dusty-cam` command and sets `func`, which the core
calls with the parsed arguments.
"""
from . import cli

NAME = 'cam'
HELP = 'cameras: config, secrets, bundling and OTA staging (dusty-cam)'


def register(subparsers):
    p = subparsers.add_parser(NAME, help=HELP, description=cli.DESCRIPTION)
    cli.add_arguments(p)

    def func(args):
        return cli.run(args, p)

    p.set_defaults(func=func)
    return p
