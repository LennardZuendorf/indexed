"""A registered connector must be declarable in ``indexed.toml``, or say why not.

``init`` knows each type by hand, so nothing else notices a new connector.
"""

from indexed.cli.init_remote import _NAMESPACES
from indexed.cli.init_sources import _READERS
from indexed.cli.knowledge.commands._create_schema import SOURCE_SPECS
from indexed.config.source_declarations import SOURCE_KEYS
from indexed.connectors.registry import CONNECTOR_REGISTRY, get_config_namespace

#: Connector namespaces that ``[sources]`` deliberately does not take.
NOT_DECLARABLE: frozenset[str] = frozenset()


def _declared_type(connector_type: str) -> str:
    return get_config_namespace(connector_type).removeprefix("sources.")


def test_every_registered_connector_can_be_declared() -> None:
    registered = {_declared_type(kind) for kind in CONNECTOR_REGISTRY}

    assert registered - NOT_DECLARABLE == set(SOURCE_KEYS), (
        "Add the connector to config.source_declarations and `init`, "
        "or list it in NOT_DECLARABLE."
    )


def test_init_recognises_every_stored_type_of_a_declared_source() -> None:
    assert set(_READERS) == set(SOURCE_KEYS)
    for kind in CONNECTOR_REGISTRY:
        declared = _declared_type(kind)
        if declared not in NOT_DECLARABLE:
            assert kind in _READERS[declared], kind


def test_init_can_build_every_declarable_type() -> None:
    assert set(SOURCE_KEYS) <= set(SOURCE_SPECS)


def test_init_hides_every_registered_table_while_building_another() -> None:
    # Declarable or not: a partial table of any connector fails the validation.
    assert set(_NAMESPACES) == {_declared_type(kind) for kind in CONNECTOR_REGISTRY}
