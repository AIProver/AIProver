"""What the routes accept: the settings of a run, a model, and an address of models, with the reasons of a refusal."""

import contextlib

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from prover.lean import gates, lean

MAX_USD = 1000  # the most that the page may set as the limit of one stage


@contextlib.contextmanager
def refused(status: int):
    """Answers a ValueError of the block, which gives the reason of a refusal, with the HTTP status `status`."""
    try:
        yield
    except ValidationError as error:  # its own text names each field with a link to the documentation
        raise HTTPException(status, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())) from None
    except ValueError as error:
        raise HTTPException(status, str(error)) from None


class Submission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field("", max_length=120)  # by default the page shows the statement's first words
    statement: str = ""  # by default the theorem of `formal`
    formal: str = ""  # the statement in Lean, which is then proved as it is
    notes: str = ""
    model: dict[str, str]
    usd: float = Field(gt=0, le=MAX_USD, strict=True)
    mode: str = "full"
    library: str = ""
    lean: str = ""  # a Lean release; by default the pinned one
    turns: int | None = Field(None, ge=2, le=10_000)  # of a session: replies of the model, and for Codex tool calls
    minutes: int | None = Field(None, ge=1, le=1440)  # of a session

    @model_validator(mode="after")
    def complete(self):
        """A statement of spaces or invisible characters, such as U+200B, would start a run on nothing."""
        visible = lambda text: any(c.isprintable() and not c.isspace() for c in text)
        if visible(self.formal):
            if self.mode == "prove":
                raise ValueError("a Lean statement needs a mode that formalizes")
            try:
                self.formal, theorem = gates.given_statement(self.formal)
            except ValueError as error:
                raise ValueError(f"the Lean statement cannot be used: {error}") from None
            self.statement = self.statement if visible(self.statement) else theorem
        elif not visible(self.statement):
            raise ValueError("the statement is empty")
        return self


class Model(BaseModel):
    name: str
    model: str
    api_base: str = ""
    api_key: str = ""
    input_price: float | None = Field(None, ge=0, allow_inf_nan=False)  # US dollars per million tokens
    output_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    max_tokens: int | None = Field(None, ge=1)  # of one reply
    context: int | None = Field(None, ge=1)  # tokens; by default what the server tells
    replace: bool = False  # the model of this name


class Endpoint(BaseModel):
    api_base: str
    api_key: str = ""
    name: str = ""  # of the model that is edited, whose key serves at the same address


def release(name: str) -> str:
    """The installed Lean release `name`, by default the pinned one."""
    if (name := name or lean.PINNED) not in lean.installed():
        raise HTTPException(400, f"the Lean release {name!r} is not installed; Setup installs it")
    return name
