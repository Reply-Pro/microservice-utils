from types import SimpleNamespace

from pydantic import BaseModel

from microservice_utils import commands
from microservice_utils.commands import Command, CommandEnvelope


class User(BaseModel):
    email: str


class AddNewAccount(Command):
    title: str
    admin: User


def test_command_name_is_the_class_name():
    command = AddNewAccount(title="Pecan", admin=User(email="random@test.com"))

    assert AddNewAccount.name == "AddNewAccount"
    assert command.name == "AddNewAccount"


def test_command_envelope_to_publishable_json(monkeypatch):
    monkeypatch.setattr(commands, "time", SimpleNamespace(time=lambda: 1691003400.75))
    command = AddNewAccount(
        title="New Pecan Ventures", admin=User(email="random@test.com")
    )

    message = CommandEnvelope.create(command)
    assert message.command == "AddNewAccount"
    assert message.timestamp == 1691003400
    assert message.parameters == command

    publishable = message.to_publishable_json()

    assert isinstance(publishable, bytes)
    assert command.model_dump_json().encode("utf-8") in publishable


def test_command_envelope_from_published_json():
    raw_message = b"""
    {"command": "AddNewAccount", "parameters": {"title": "Walnut Marine",
    "admin": {"email": "random@test.com"}}, "timestamp": 1691003400}
    """

    message = CommandEnvelope.from_published_json(raw_message)

    assert message.command == "AddNewAccount"
    assert message.parameters.model_dump() == {
        "title": "Walnut Marine",
        "admin": {"email": "random@test.com"},
    }
    assert message.timestamp == 1691003400
