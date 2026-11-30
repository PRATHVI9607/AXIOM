# fixture: entry points that must NOT be reported as dead
import click
import pytest
from base import Base, register


@app.get("/items")
def list_items():
    return []


@router.post("/items")
async def add_item():
    return 1


@click.command()
def cli_cmd():
    return 2


@pytest.fixture
def db():
    return 3


@event.on("start")
def on_start():
    return 4


@celery.task
def job():
    return 5


class Child(Base):
    def run(self):  # overrides Base.run
        return 6

    def __repr__(self):
        return "x"

    @property
    def size(self):
        return 7


def cb_a():
    return 8


def cb_b():
    return 9


def main():
    list(map(cb_a, [1]))
    register(handler=cb_b)


if __name__ == "__main__":
    main()
