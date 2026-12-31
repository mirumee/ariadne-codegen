import ast

import pytest
from graphql import (
    GraphQLEnumType,
    GraphQLEnumValue,
    GraphQLSchema,
    build_ast_schema,
    parse,
)

from ariadne_codegen.client_generators.constants import ENUM_CLASS, ENUM_MODULE
from ariadne_codegen.client_generators.enums import EnumsGenerator
from ariadne_codegen.exceptions import ParsingError

from ..utils import (
    compare_ast,
    filter_ast_objects,
    filter_class_defs,
    filter_imports,
    get_class_def,
)


def test_generate_returns_module_with_correct_imports():
    schema_str = """
    enum CustomEnum {
        VALUE1
        VALUE2
    }
    """
    expected_import = ast.ImportFrom(
        module=ENUM_MODULE, names=[ast.alias(name=ENUM_CLASS)], level=0
    )
    generator = EnumsGenerator(schema=build_ast_schema(parse(schema_str)))

    module = generator.generate()

    import_ = module.body[0]
    assert compare_ast(import_, expected_import)


def test_generate_returns_module_with_enum_class_definition():
    schema_str = """
    enum CustomEnum {
        VALUE1
        VALUE2
        from
        import
    }
    """
    expected_class_def = ast.ClassDef(
        name="CustomEnum",
        bases=[ast.Name(id="str"), ast.Name(id=ENUM_CLASS)],
        keywords=[],
        decorator_list=[],
        body=[
            ast.Assign(
                targets=[ast.Name(id="VALUE1")], value=ast.Constant(value="VALUE1")
            ),
            ast.Assign(
                targets=[ast.Name(id="VALUE2")], value=ast.Constant(value="VALUE2")
            ),
            ast.Assign(
                targets=[ast.Name(id="from_")], value=ast.Constant(value="from")
            ),
            ast.Assign(
                targets=[ast.Name(id="import_")], value=ast.Constant(value="import")
            ),
        ],
        type_params=[],
    )
    generator = EnumsGenerator(schema=build_ast_schema(parse(schema_str)))

    module = generator.generate()

    assert generator.get_generated_public_names() == ["CustomEnum"]
    class_def = get_class_def(module)
    assert class_def.name == "CustomEnum"
    assert compare_ast(class_def, expected_class_def)


def test_generate_returns_module_with_enum_class_definition_for_every_enum():
    schema_str = """
    enum TestEnumA {
        VALUE1
        VALUE2
    }

    enum TestEnumB {
        A
        B
        C
    }

    enum TestEnumC {
        A1
        B2
        C3
        D4
        E5
    }
    """
    expected_class_defs = [
        ast.ClassDef(
            name="TestEnumA",
            bases=[ast.Name(id="str"), ast.Name(id=ENUM_CLASS)],
            keywords=[],
            decorator_list=[],
            body=[
                ast.Assign(
                    targets=[ast.Name(id="VALUE1")], value=ast.Constant(value="VALUE1")
                ),
                ast.Assign(
                    targets=[ast.Name(id="VALUE2")], value=ast.Constant(value="VALUE2")
                ),
            ],
            type_params=[],
        ),
        ast.ClassDef(
            name="TestEnumB",
            bases=[ast.Name(id="str"), ast.Name(id=ENUM_CLASS)],
            keywords=[],
            decorator_list=[],
            body=[
                ast.Assign(targets=[ast.Name(id="A")], value=ast.Constant(value="A")),
                ast.Assign(targets=[ast.Name(id="B")], value=ast.Constant(value="B")),
                ast.Assign(targets=[ast.Name(id="C")], value=ast.Constant(value="C")),
            ],
            type_params=[],
        ),
        ast.ClassDef(
            name="TestEnumC",
            bases=[ast.Name(id="str"), ast.Name(id=ENUM_CLASS)],
            keywords=[],
            decorator_list=[],
            body=[
                ast.Assign(targets=[ast.Name(id="A1")], value=ast.Constant(value="A1")),
                ast.Assign(targets=[ast.Name(id="B2")], value=ast.Constant(value="B2")),
                ast.Assign(targets=[ast.Name(id="C3")], value=ast.Constant(value="C3")),
                ast.Assign(targets=[ast.Name(id="D4")], value=ast.Constant(value="D4")),
                ast.Assign(targets=[ast.Name(id="E5")], value=ast.Constant(value="E5")),
            ],
            type_params=[],
        ),
    ]
    generator = EnumsGenerator(schema=build_ast_schema(parse(schema_str)))

    module = generator.generate()

    assert generator.get_generated_public_names() == [
        "TestEnumA",
        "TestEnumB",
        "TestEnumC",
    ]
    class_defs = filter_class_defs(module)
    assert compare_ast(class_defs, expected_class_defs)


def test_generate_triggers_generate_enums_module_hook(mocked_plugin_manager):
    generator = EnumsGenerator(
        schema=GraphQLSchema(), plugin_manager=mocked_plugin_manager
    )

    generator.generate()

    assert mocked_plugin_manager.generate_enums_module.called


def test_generate_triggers_generate_enum_hook_for_every_definition(
    mocked_plugin_manager,
):
    schema_str = """
    enum TestEnumAB {
        A
        B
    }
    enum TestEnumCD {
        C
        D
    }
    """
    generator = EnumsGenerator(
        schema=build_ast_schema(parse(schema_str)), plugin_manager=mocked_plugin_manager
    )

    generator.generate()

    assert mocked_plugin_manager.generate_enum.call_count == 2
    _, call0_enum_type = mocked_plugin_manager.generate_enum.mock_calls[0].args
    _, call1_enum_type = mocked_plugin_manager.generate_enum.mock_calls[1].args
    assert isinstance(call0_enum_type, GraphQLEnumType)
    assert call0_enum_type.name == "TestEnumAB"
    assert isinstance(call1_enum_type, GraphQLEnumType)
    assert call1_enum_type.name == "TestEnumCD"


@pytest.mark.parametrize(
    "types_to_include, public_names",
    [
        (None, ["EnumA", "EnumB", "EnumC"]),
        (["EnumA", "EnumC"], ["EnumA", "EnumC"]),
        (["EnumA", "EnumA", "EnumA"], ["EnumA"]),
    ],
)
def test_generate_returns_module_with_filtered_classes(types_to_include, public_names):
    schema_str = """
    enum EnumA {
      A1
      A2
    }

    enum EnumB {
      B1
      B2
    }

    enum EnumC {
      C1
      C2
    }
    """

    generator = EnumsGenerator(schema=build_ast_schema(parse(schema_str)))
    module = generator.generate(types_to_include=types_to_include)

    class_names = [c.name for c in filter_class_defs(module)]
    assert sorted(generator.get_generated_public_names()) == sorted(public_names)
    assert sorted(class_names) == sorted(public_names)


def test_enum_value_builtin_name_gets_underscore_suffix():
    """Enum value that is a Python builtin (e.g. 'type') gets trailing underscore."""
    schema_str = """
    enum Reserved {
        type
        int
        str
    }
    """
    generator = EnumsGenerator(schema=build_ast_schema(parse(schema_str)))
    module = generator.generate()
    class_def = get_class_def(module)
    names = [
        t.id for a in class_def.body for t in a.targets if isinstance(a, ast.Assign)
    ]
    assert names == ["type_", "int_", "str_"]


def test_generate_triggers_process_name_hook_for_every_enum_value(
    mocked_plugin_manager,
):
    """process_name is called for each enum value when plugin_manager is provided."""
    schema_str = """
    enum TestEnum {
        A
        B
        C
    }
    """
    generator = EnumsGenerator(
        schema=build_ast_schema(parse(schema_str)), plugin_manager=mocked_plugin_manager
    )
    generator.generate()
    assert mocked_plugin_manager.process_name.call_count == 3
    names_passed = [c.args[0] for c in mocked_plugin_manager.process_name.mock_calls]
    assert names_passed == ["A", "B", "C"]


def test_generate_with_enums_as_literals_returns_literal_aliases():
    schema_str = """
    enum CustomEnum {
        VALUE1
        VALUE2
        from
    }

    enum SingleValueEnum {
        ONLY
    }
    """
    generator = EnumsGenerator(
        schema=build_ast_schema(parse(schema_str)), enums_as_literals=True
    )

    module = generator.generate()
    assert generator.get_generated_public_names() == ["CustomEnum", "SingleValueEnum"]
    assert compare_ast(
        filter_imports(module),
        [ast.ImportFrom(module="typing", names=[ast.alias(name="Literal")], level=0)],
    )
    assert not filter_class_defs(module)
    assignments = filter_ast_objects(module, ast.Assign)
    assert [ast.unparse(assignment.targets[0]) for assignment in assignments] == [
        "CustomEnum",
        "SingleValueEnum",
    ]
    assert compare_ast(
        assignments[0].value,
        ast.parse('Literal["VALUE1", "VALUE2", "from"]', mode="eval").body,
    )
    assert compare_ast(
        assignments[1].value, ast.parse('Literal["ONLY"]', mode="eval").body
    )


def test_generate_with_enums_as_literals_returns_filtered_aliases():
    schema_str = """
    enum EnumA {
        A1
        A2
    }

    enum EnumB {
        B1
        B2
    }
    """
    generator = EnumsGenerator(
        schema=build_ast_schema(parse(schema_str)), enums_as_literals=True
    )

    module = generator.generate(types_to_include=["EnumB"])

    assert generator.get_generated_public_names() == ["EnumB"]
    assignments = filter_ast_objects(module, ast.Assign)
    assert [ast.unparse(assignment.targets[0]) for assignment in assignments] == [
        "EnumB"
    ]
    assert compare_ast(
        assignments[0].value,
        ast.parse('Literal["B1", "B2"]', mode="eval").body,
    )


def test_generate_with_enums_as_literals_uses_graphql_names():
    enum_type = GraphQLEnumType(
        name="Mapped",
        values={
            "FIRST": GraphQLEnumValue(value=1),
            "SECOND": GraphQLEnumValue(value=2),
        },
    )
    generator = EnumsGenerator(
        schema=GraphQLSchema(types=[enum_type]), enums_as_literals=True
    )

    module = generator.generate()

    assignments = filter_ast_objects(module, ast.Assign)
    assert compare_ast(
        assignments[0].value,
        ast.parse('Literal["FIRST", "SECOND"]', mode="eval").body,
    )


def test_generate_with_enums_as_literals_skips_generate_enum_hook(
    mocked_plugin_manager,
):
    schema_str = """
    enum TestEnum {
        A
        B
    }
    """
    generator = EnumsGenerator(
        schema=build_ast_schema(parse(schema_str)),
        plugin_manager=mocked_plugin_manager,
        enums_as_literals=True,
    )

    generator.generate()

    assert not mocked_plugin_manager.generate_enum.called
    assert mocked_plugin_manager.generate_enums_module.called


def test_generate_with_enums_as_literals_raises_for_enum_without_values():
    schema = GraphQLSchema(types=[GraphQLEnumType(name="Empty", values={})])

    with pytest.raises(ParsingError):
        EnumsGenerator(schema=schema, enums_as_literals=True)
