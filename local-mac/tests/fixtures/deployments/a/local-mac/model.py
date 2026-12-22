"""A fake model for the mac.py tests."""


def install(ctx):
    return 0


def command(ctx):
    return ["/bin/echo", str(ctx.port)], {"PATH": "/bin"}


def test(ctx):
    return 0
