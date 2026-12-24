"""``ptahcad.api.data``: values of a program for another program."""

import pytest

from ptahcad.api import CompileResult, data
from tests.support import compile_ok

SOURCE = """
let pins = [17, 27]
let long = 120mm
let turn = 90deg
let machine = {
    name = "essai", speed = 300, ready = true, arm = {length = long / 2, angle = turn},
    pins = pins, wait = 0.3s,
}
part plate {
    material = PLA
    geometry = box(10mm, 10mm, 2mm)
}
"""


@pytest.fixture(scope="module")
def result() -> CompileResult:
    return compile_ok(SOURCE)


def test_a_record_reads_as_plain_values(result: CompileResult) -> None:
    assert data(result, "machine") == {
        "name": "essai",
        "speed": 300,
        "ready": True,
        "arm": {"length": 60, "angle": 90},
        "pins": [17, 27],
        "wait": 0.3,
    }


def test_a_path_goes_into_the_record(result: CompileResult) -> None:
    assert data(result, "machine.arm.length") == 60


def test_an_unknown_name_is_an_error(result: CompileResult) -> None:
    with pytest.raises(KeyError):
        data(result, "nothing")


@pytest.mark.parametrize("catalogue", ["computers", "servos"])
def test_every_model_of_a_catalogue_has_the_same_fields(catalogue: str) -> None:
    # Lists hold one type: a field given to a single model breaks every program that compares them.
    names = f"let names = [x.name for x in {catalogue}.all()]"
    assert len(data(compile_ok(f"import catalog.{catalogue}\n{names}\n"), "names")) > 3
