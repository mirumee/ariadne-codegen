import ast
from typing import Optional, cast
from warnings import warn

from graphql import GraphQLEnumType, GraphQLSchema

from ..codegen import (
    generate_assign,
    generate_class_def,
    generate_constant,
    generate_import_from,
    generate_module,
    generate_name,
    generate_subscript,
    generate_tuple,
)
from ..exceptions import ParsingError
from ..plugins.manager import PluginManager
from ..utils import process_name
from .constants import ENUM_CLASS, ENUM_MODULE, LITERAL, TYPING_MODULE


class EnumsGenerator:
    def __init__(
        self,
        schema: GraphQLSchema,
        plugin_manager: Optional[PluginManager] = None,
        enums_as_literals: bool = False,
    ) -> None:
        self.schema = schema
        self.plugin_manager = plugin_manager
        self.enums_as_literals = enums_as_literals

        self._generated_public_names: list[str] = []
        self._imports: list[ast.ImportFrom] = (
            [generate_import_from([LITERAL], TYPING_MODULE)]
            if enums_as_literals
            else [generate_import_from([ENUM_CLASS], ENUM_MODULE)]
        )
        self._enum_defs: list[tuple[str, ast.stmt]] = []
        self._enum_definitions: dict[str, GraphQLEnumType] = {}
        for definition in self._filter_enum_types():
            name, enum_def = self._parse_enum_definition(definition)
            self._enum_defs.append((name, enum_def))
            self._enum_definitions[name] = definition

    def generate(self, types_to_include: Optional[list[str]] = None) -> ast.Module:
        enum_defs = self._filter_enum_defs(types_to_include)
        self._warn_about_deprecated_values(enum_defs)
        self._generated_public_names = [name for name, _ in enum_defs]

        module = generate_module(
            body=cast(list[ast.stmt], self._imports)
            + [enum_def for _, enum_def in enum_defs]
        )

        if self.plugin_manager:
            module = self.plugin_manager.generate_enums_module(module)

        return module

    def get_generated_public_names(self) -> list[str]:
        return self._generated_public_names

    def _filter_enum_types(self) -> list[GraphQLEnumType]:
        return [
            definition
            for name, definition in self.schema.type_map.items()
            if isinstance(definition, GraphQLEnumType) and not name.startswith("__")
        ]

    def _parse_enum_definition(
        self, definition: GraphQLEnumType
    ) -> tuple[str, ast.stmt]:
        if self.enums_as_literals:
            return definition.name, self._generate_enum_literal(definition)

        fields: list[ast.stmt] = []
        for lineno, (val_name, val_def) in enumerate(
            definition.values.items(), start=1
        ):
            name = process_name(
                val_name,
                convert_to_snake_case=False,
                plugin_manager=self.plugin_manager,
            )
            fields.append(
                generate_assign([name], generate_constant(val_def.value), lineno)
            )

        class_def = generate_class_def(
            name=definition.name,
            base_names=["str", ENUM_CLASS],
            body=cast(list[ast.stmt], fields),
        )
        if self.plugin_manager:
            class_def = self.plugin_manager.generate_enum(class_def, definition)
        return class_def.name, class_def

    def _generate_enum_literal(self, definition: GraphQLEnumType) -> ast.Assign:
        # GraphQL enum names are the strings sent over the wire. The schema's
        # internal values never leave the server, so the Literal alias has to
        # contain the names. No process_name hook: these are not identifiers.
        values: list[ast.expr] = [generate_constant(name) for name in definition.values]
        if not values:
            raise ParsingError(
                f"Cannot generate a Literal alias for enum '{definition.name}' "
                "without values."
            )
        slice_ = values[0] if len(values) == 1 else generate_tuple(values)
        return generate_assign(
            targets=[definition.name],
            value=generate_subscript(value=generate_name(LITERAL), slice_=slice_),
        )

    def _warn_about_deprecated_values(
        self, enum_defs: list[tuple[str, ast.stmt]]
    ) -> None:
        """Warn only about enums included in the generated module.

        A schema usually defines more enums than the generated package uses.
        """
        for name, _ in enum_defs:
            definition = self._enum_definitions.get(name)
            if not definition:
                continue

            for val_name, val_def in definition.values.items():
                if val_def.deprecation_reason:
                    # stacklevel=2 keeps the warning attributed to this module.
                    warn(
                        f"Enum value '{val_name}' on enum '{definition.name}' is "
                        f"deprecated: {val_def.deprecation_reason}",
                        DeprecationWarning,
                        stacklevel=2,
                    )

    def _filter_enum_defs(
        self, types_to_include: Optional[list[str]] = None
    ) -> list[tuple[str, ast.stmt]]:
        if types_to_include is None:
            return self._enum_defs

        return [
            (name, enum_def)
            for name, enum_def in self._enum_defs
            if name in types_to_include
        ]
