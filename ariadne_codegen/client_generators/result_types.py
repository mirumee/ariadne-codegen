import ast
from copy import copy, deepcopy
from typing import Any, Optional, Union, cast
from warnings import warn

from graphql import (
    REMOVE,
    DirectiveNode,
    ExecutableDefinitionNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLAbstractType,
    GraphQLField,
    GraphQLNamedType,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLString,
    GraphQLUnionType,
    InlineFragmentNode,
    NameNode,
    Node,
    OperationDefinitionNode,
    OperationType,
    SelectionNode,
    SelectionSetNode,
    StringValueNode,
    Visitor,
    is_abstract_type,
    print_ast,
    visit,
)

from ..codegen import (
    generate_ann_assign,
    generate_assign,
    generate_class_def,
    generate_constant,
    generate_import_from,
    generate_model_rebuild_calls,
    generate_module,
    generate_name,
    generate_pass,
    generate_pydantic_field,
)
from ..exceptions import NotSupported, ParsingError
from ..plugins.manager import PluginManager
from ..utils import needs_explicit_alias, process_name, str_to_pascal_case
from .constants import (
    ALIAS_KEYWORD,
    ANNOTATED,
    ANY,
    BASE_MODEL_CLASS_NAME,
    BEFORE_VALIDATOR,
    DEFAULT_KEYWORD,
    DISCRIMINATOR_KEYWORD,
    FIELD_CLASS,
    LITERAL,
    MIXIN_FROM_NAME,
    MIXIN_IMPORT_NAME,
    MIXIN_NAME,
    OPTIONAL,
    PYDANTIC_MODULE,
    TYPENAME_ALIAS,
    TYPENAME_FIELD_NAME,
    TYPING_MODULE,
    UNION,
)
from .result_fields import FieldContext, is_union, parse_operation_field
from .scalars import ScalarData, generate_scalar_imports
from .types import CodegenResultFieldType


class ResultTypesGenerator:
    def __init__(
        self,
        schema: GraphQLSchema,
        operation_definition: ExecutableDefinitionNode,
        enums_module_name: str,
        fragments_module_name: Optional[str] = None,
        fragments_definitions: Optional[dict[str, FragmentDefinitionNode]] = None,
        base_model_import: Optional[ast.ImportFrom] = None,
        convert_to_snake_case: bool = True,
        custom_scalars: Optional[dict[str, ScalarData]] = None,
        plugin_manager: Optional[PluginManager] = None,
        default_optional_fields_to_none: bool = False,
        include_typename: bool = True,
        defer_model_build: bool = False,
        use_alias_generator: bool = False,
    ) -> None:
        self.schema = schema
        self.operation_definition = operation_definition
        if not self.operation_definition.name:
            raise NotSupported("Operations without name are not supported.")
        self._operation_name = self.operation_definition.name.value
        self.enums_module_name = enums_module_name
        self.fragments_module_name = fragments_module_name
        self.fragments_definitions = (
            fragments_definitions if fragments_definitions else {}
        )
        self.custom_scalars = custom_scalars if custom_scalars else {}
        self.convert_to_snake_case = convert_to_snake_case
        self.plugin_manager = plugin_manager
        self.default_optional_fields_to_none = default_optional_fields_to_none
        self.include_typename = include_typename
        self.defer_model_build = defer_model_build
        self.use_alias_generator = use_alias_generator

        self._imports: list[ast.ImportFrom] = [
            generate_import_from(
                [OPTIONAL, UNION, ANY, LITERAL, ANNOTATED], TYPING_MODULE
            ),
            generate_import_from([FIELD_CLASS, BEFORE_VALIDATOR], PYDANTIC_MODULE),
            deepcopy(base_model_import)
            or generate_import_from([BASE_MODEL_CLASS_NAME], PYDANTIC_MODULE),
        ]
        self._public_names: list[str] = []
        self._used_enums: list[str] = []
        self._used_scalars: list[str] = []
        self._fragments_used_as_mixins: set[str] = set()
        self._unpacked_fragments: set[str] = set()
        # Selection sets created by merging sub-selections of the same field,
        # mapped by id to (merged selection set, original selection set from
        # the operation). Keeping the merged set as a value keeps its id stable.
        self._merged_selection_sets: dict[
            int, tuple[SelectionSetNode, SelectionSetNode]
        ] = {}

        if isinstance(
            self.operation_definition, FragmentDefinitionNode
        ) and self._unpack_fragment(self.operation_definition):
            self._class_defs = []
        else:
            self._class_defs = self._parse_type_definition(
                class_name=str_to_pascal_case(self._operation_name),
                type_name=self._get_operation_type_name(self.operation_definition),
                selection_set=self.operation_definition.selection_set,
                extra_bases=self._get_extra_bases_from_mixin_directives(
                    self.operation_definition
                ),
            )

        self._add_enums_scalars_fragments_imports()

    def _get_operation_type_name(self, definition: ExecutableDefinitionNode) -> str:
        if isinstance(definition, FragmentDefinitionNode):
            return definition.type_condition.name.value

        if (
            isinstance(definition, OperationDefinitionNode)
            and definition.operation == OperationType.QUERY
            and self.schema.query_type
        ):
            return self.schema.query_type.name

        if (
            isinstance(definition, OperationDefinitionNode)
            and definition.operation == OperationType.MUTATION
            and self.schema.mutation_type
        ):
            return self.schema.mutation_type.name

        if (
            isinstance(definition, OperationDefinitionNode)
            and definition.operation == OperationType.SUBSCRIPTION
            and self.schema.subscription_type
        ):
            return self.schema.subscription_type.name

        raise NotSupported(f"Not supported operation type: {definition}")

    def generate(self) -> ast.Module:
        definitions = self._collapse_fragment_only_classes(self._class_defs)
        model_rebuild_calls = generate_model_rebuild_calls(
            [node for node in definitions if isinstance(node, ast.ClassDef)],
            self.defer_model_build,
        )

        module_body = (
            cast(list[ast.stmt], self._imports)
            + definitions
            + cast(list[ast.stmt], model_rebuild_calls)
        )

        module = generate_module(module_body)
        if self.plugin_manager:
            module = self.plugin_manager.generate_result_types_module(
                module, operation_definition=self.operation_definition
            )
        return module

    def _collapse_fragment_only_classes(
        self, class_defs: list[ast.ClassDef]
    ) -> list[ast.stmt]:
        """Bind a name that only spreads one fragment straight to that fragment.

        `class OpNode(Fragment): pass` adds only a name, and the name is not free:
        Pydantic resolves the forward references `OpNode` *inherits* against its
        own module, so every nested class of the fragment must be imported here to
        be found (see `PackageGenerator._mixin_forward_ref_import`). `OpNode =
        Fragment` needs neither those imports nor a second model, and stays correct
        however a Python version evaluates inherited annotations.
        """
        mixin_bases = {
            str_to_pascal_case(name) for name in self._fragments_used_as_mixins
        }
        return [
            (
                generate_assign(
                    targets=[class_def.name],
                    value=generate_name(cast(ast.Name, class_def.bases[0]).id),
                )
                if self._only_spreads_fragment(class_def, mixin_bases)
                else class_def
            )
            for class_def in class_defs
        ]

    @staticmethod
    def _only_spreads_fragment(class_def: ast.ClassDef, mixin_bases: set[str]) -> bool:
        """True for `class X(SomeFragment): pass` and nothing else.

        More than one base (merged fragments or a `@mixin`) or a non-empty body
        (fields of its own) means a real subclass is needed.
        """
        return (
            len(class_def.bases) == 1
            and isinstance(class_def.bases[0], ast.Name)
            and class_def.bases[0].id in mixin_bases
            and len(class_def.body) == 1
            and isinstance(class_def.body[0], ast.Pass)
        )

    def get_imports(self) -> list[ast.ImportFrom]:
        return self._imports

    def get_classes(self) -> list[ast.ClassDef]:
        return self._class_defs

    def get_operation_as_str(self) -> str:
        operation_str = print_ast(
            self._get_node_without_mixin_directive(self.operation_definition)
        )
        if self._fragments_used_as_mixins or self._unpacked_fragments:
            for used_fragment in sorted(self._get_all_related_fragments()):
                operation_str += "\n\n" + print_ast(
                    self._get_node_without_mixin_directive(
                        self.fragments_definitions[used_fragment]
                    )
                )

        if self.plugin_manager:
            operation_str = self.plugin_manager.generate_operation_str(
                operation_str, operation_definition=self.operation_definition
            )
        return operation_str

    def get_generated_public_names(self) -> list[str]:
        return self._public_names

    def get_unpacked_fragments(self) -> set[str]:
        return self._unpacked_fragments

    def get_fragments_used_as_mixins(self) -> set[str]:
        return self._fragments_used_as_mixins

    def get_used_enums(self) -> list[str]:
        return self._used_enums

    def _parse_type_definition(
        self,
        class_name: str,
        type_name: str,
        selection_set: SelectionSetNode,
        add_typename: bool = False,
        extra_bases: Optional[list[str]] = None,
        typename_values: Optional[list[str]] = None,
    ) -> list[ast.ClassDef]:
        if class_name in self._public_names:
            return []
        self._public_names.append(class_name)

        resolved_selection_set, fragments = self._resolve_selection_set(
            selection_set, type_name
        )
        if add_typename:
            (
                resolved_selection_set,
                selection_set.selections,
            ) = self._add_typename_field_to_selections(
                resolved_selection_set, selection_set
            )

        if fragments:
            class_bases = [str_to_pascal_case(f) for f in sorted(fragments)]
        else:
            class_bases = [BASE_MODEL_CLASS_NAME]
        if extra_bases:
            class_bases.extend(extra_bases)
        class_def = generate_class_def(class_name, class_bases)

        extra_classes = []
        for lineno, field in enumerate(
            resolved_selection_set,
            start=1,
        ):
            field_name = self._get_field_name(field)
            name = self._process_field_name(field_name, field=field)
            field_definition = self._get_field_from_schema(type_name, field.name.value)
            self._warn_about_deprecations(field, field_definition, type_name)
            annotation, default_value, field_context = parse_operation_field(
                schema=self.schema,
                field=field,
                type_=cast(CodegenResultFieldType, field_definition.type),
                directives=field.directives,
                class_name=class_name + str_to_pascal_case(name),
                typename_values=typename_values,
                custom_scalars=self.custom_scalars,
                fragments_definitions=self.fragments_definitions,
                include_typename=self.include_typename,
            )

            field_implementation = generate_ann_assign(
                target=generate_name(name),
                annotation=annotation,
                lineno=lineno,
                value=default_value,
            )
            field_implementation = self._process_field_implementation(
                field_implementation, field_schema_name=field_name, field=field
            )

            class_def.body.append(field_implementation)

            extra_classes.extend(
                self._parse_field_selection_set_types(
                    selection_set=field.selection_set,
                    field_context=field_context,
                    extra_bases=self._get_extra_bases_from_mixin_directives(field),
                )
            )
            self._used_enums.extend(field_context.enums)
            self._used_scalars.extend(field_context.custom_scalars)

        if not class_def.body:
            class_def.body.append(generate_pass())

        if self.plugin_manager:
            class_def = self.plugin_manager.generate_result_class(
                class_def,
                operation_definition=self.operation_definition,
                selection_set=selection_set,
            )

        return [class_def] + extra_classes

    def _resolve_selection_set(
        self, selection_set: SelectionSetNode, root_type: str = ""
    ) -> tuple[list[FieldNode], set[str]]:
        fields = []
        fragments = set()
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                fields.append(selection)
            elif isinstance(selection, FragmentSpreadNode):
                fragment_def = self.fragments_definitions[selection.name.value]
                root_type_def = self.schema.type_map[root_type]
                fragment_root_type_def = self.schema.type_map[
                    fragment_def.type_condition.name.value
                ]
                if not self._unpack_fragment(fragment_def, root_type_def):
                    fragments.add(selection.name.value)
                elif fragment_def.type_condition.name.value == root_type or (
                    is_abstract_type(fragment_root_type_def)
                    and self.schema.is_sub_type(
                        cast(GraphQLAbstractType, fragment_root_type_def),
                        root_type_def,
                    )
                ):
                    self._unpacked_fragments.add(selection.name.value)
                    sub_fields, sub_fragments = self._resolve_selection_set(
                        fragment_def.selection_set, root_type
                    )
                    fields.extend(sub_fields)
                    fragments = fragments.union(sub_fragments)
            elif isinstance(selection, InlineFragmentNode):
                root_type_value = self._get_inline_fragment_root_type(
                    selection.type_condition.name.value, root_type
                )
                if root_type_value:
                    sub_fields, sub_fragments = self._resolve_selection_set(
                        selection.selection_set, root_type_value
                    )
                    fields.extend(sub_fields)
                    fragments = fragments.union(sub_fragments)
        self._fragments_used_as_mixins = self._fragments_used_as_mixins.union(
            set(fragments)
        )

        return self._merge_fields(fields), fragments

    def _merge_fields(self, fields: list[FieldNode]) -> list[FieldNode]:
        """Merge fields with the same response name, like GraphQL does.

        Fields can be selected more than once, e.g. by inline fragments on
        different interfaces implemented by the same type. Only one model field
        is generated for them, so their sub-selections are merged into it.
        """
        merged: dict[str, FieldNode] = {}
        for field in fields:
            name = self._get_field_name(field)
            existing = merged.get(name)
            if existing is None:
                merged[name] = field
            elif existing.selection_set and field.selection_set:
                merged[name] = self._merge_field_selection_sets(existing, field)
        return list(merged.values())

    def _merge_field_selection_sets(
        self, field: FieldNode, other: FieldNode
    ) -> FieldNode:
        selection_set = cast(SelectionSetNode, field.selection_set)
        other_selection_set = cast(SelectionSetNode, other.selection_set)
        merged_selection_set = SelectionSetNode(
            selections=(*selection_set.selections, *other_selection_set.selections)
        )
        self._merged_selection_sets[id(merged_selection_set)] = (
            merged_selection_set,
            self._get_original_selection_set(selection_set),
        )
        merged_field = copy(field)
        merged_field.selection_set = merged_selection_set
        return merged_field

    def _get_original_selection_set(
        self, selection_set: SelectionSetNode
    ) -> SelectionSetNode:
        _, original = self._merged_selection_sets.get(
            id(selection_set), (selection_set, selection_set)
        )
        return original

    def _get_inline_fragment_root_type(
        self, selection_value: str, root_type: str
    ) -> Optional[str]:
        type_ = self.schema.type_map.get(root_type)
        if not type_:
            return None

        if isinstance(type_, GraphQLObjectType) and selection_value in {
            interface.name for interface in type_.interfaces
        }:
            return selection_value

        if selection_value == root_type:
            return root_type

        return None

    def _unpack_fragment(
        self,
        fragment_def: FragmentDefinitionNode,
        root_type_def: Optional[GraphQLNamedType] = None,
    ) -> bool:
        if fragment_def.name and isinstance(
            self.schema.type_map.get(fragment_def.type_condition.name.value),
            GraphQLUnionType,
        ):
            return True
        if (
            root_type_def
            and fragment_def.type_condition.name.value != root_type_def.name
        ):
            return True
        for fragment_selection in fragment_def.selection_set.selections:
            if isinstance(fragment_selection, InlineFragmentNode):
                return True
        return False

    def _add_typename_field_to_selections(
        self, resolved_fields: list[FieldNode], selection_set: SelectionSetNode
    ) -> tuple[list[FieldNode], tuple[SelectionNode, ...]]:
        if not self.include_typename:
            # Don't add __typename to fields or selections when include_typename=False
            return resolved_fields, selection_set.selections

        field_names = {f.name.value for f in resolved_fields}
        if TYPENAME_FIELD_NAME not in field_names:
            typename_field = FieldNode(name=NameNode(value=TYPENAME_FIELD_NAME))
            original_selection_set = self._get_original_selection_set(selection_set)
            if original_selection_set is not selection_set:
                # Merged selection set isn't part of the operation, so request
                # __typename in the selection set it was created from.
                original_selection_set.selections = (
                    typename_field,
                    *original_selection_set.selections,
                )
            return [typename_field, *resolved_fields], (
                typename_field,
                *selection_set.selections,
            )
        return resolved_fields, selection_set.selections

    def _get_field_name(self, field: FieldNode) -> str:
        if field.alias:
            return field.alias.value
        return field.name.value

    def _process_field_name(self, name: str, field: FieldNode) -> str:
        if name == TYPENAME_FIELD_NAME:
            return TYPENAME_ALIAS
        return process_name(
            name,
            convert_to_snake_case=self.convert_to_snake_case,
            plugin_manager=self.plugin_manager,
            node=field,
            trim_leading_underscore=True,
            handle_pydantic_resrved_field_names=True,
        )

    def _warn_about_deprecations(
        self, field: FieldNode, field_definition: GraphQLField, type_name: str
    ) -> None:
        """Warn about the deprecated parts of the schema this selection uses."""
        if field_definition.deprecation_reason:
            warn(
                f"Field '{field.name.value}' on type '{type_name}' is "
                f"deprecated: {field_definition.deprecation_reason}",
                DeprecationWarning,
                stacklevel=2,
            )

        # Nodes built in code rather than parsed can carry no arguments at all.
        for argument in field.arguments or ():
            definition = field_definition.args.get(argument.name.value)
            if definition and definition.deprecation_reason:
                warn(
                    f"Argument '{argument.name.value}' on field "
                    f"'{field.name.value}' of type '{type_name}' is "
                    f"deprecated: {definition.deprecation_reason}",
                    DeprecationWarning,
                    stacklevel=2,
                )

    def _get_field_from_schema(self, type_name: str, field_name: str) -> GraphQLField:
        try:
            return cast(GraphQLObjectType, self.schema.type_map[type_name]).fields[
                field_name
            ]
        except KeyError as exc:
            if field_name == TYPENAME_FIELD_NAME:
                return GraphQLField(
                    type_=GraphQLNonNull(
                        type_=GraphQLString,  # ty: ignore[invalid-argument-type]
                    ),
                )
            raise ParsingError(
                f"Field {field_name} not found in type {type_name}."
            ) from exc

    def _process_field_implementation(
        self,
        field_implementation: ast.AnnAssign,
        field_schema_name: str,
        field: FieldNode,
    ) -> ast.AnnAssign:
        keywords: dict[str, ast.expr] = {}

        if isinstance(field_implementation.target, ast.Name) and needs_explicit_alias(
            field_implementation.target.id, field_schema_name, self.use_alias_generator
        ):
            keywords[ALIAS_KEYWORD] = generate_constant(field_schema_name)

        if is_union(field_implementation.annotation) and self.include_typename:
            keywords[DISCRIMINATOR_KEYWORD] = generate_constant(TYPENAME_ALIAS)

        if keywords and isinstance(field_implementation.value, ast.Constant):
            keywords[DEFAULT_KEYWORD] = generate_constant(
                field_implementation.value.value
            )
        elif (
            self.default_optional_fields_to_none
            and field_implementation.value is None
            and isinstance(field_implementation.annotation, ast.Subscript)
            and isinstance(field_implementation.annotation.value, ast.Name)
            and field_implementation.annotation.value.id == OPTIONAL
        ):
            keywords[DEFAULT_KEYWORD] = generate_constant(None)

        if keywords:
            field_implementation.value = generate_pydantic_field(keywords)

        if self.plugin_manager:
            field_implementation = self.plugin_manager.generate_result_field(
                field_implementation,
                operation_definition=self.operation_definition,
                field=field,
            )

        return field_implementation

    def _get_extra_bases_from_mixin_directives(
        self, node: Union[FieldNode, ExecutableDefinitionNode]
    ) -> list[str]:
        if not node.directives:
            return []
        directives = [
            d for d in node.directives if d.name and d.name.value == MIXIN_NAME
        ]
        extra_base_classes: list[str] = []
        for directive in directives:
            arguments = self._parse_mixin_arguments(directive)
            self._imports.append(
                generate_import_from(
                    names=[arguments[MIXIN_IMPORT_NAME]],
                    from_=arguments[MIXIN_FROM_NAME],
                )
            )
            extra_base_classes.append(arguments[MIXIN_IMPORT_NAME])
        return extra_base_classes

    def _parse_mixin_arguments(self, directive: DirectiveNode) -> dict[str, str]:
        arguments = {}
        for arg in directive.arguments:
            if not (
                isinstance(arg.name, NameNode)
                and isinstance(arg.value, StringValueNode)
            ):
                msg = (
                    f"Arguments passed to {MIXIN_NAME} have to be strings."
                    f"Passed argument: {print_ast(arg)}"
                )
                raise ParsingError(msg)
            arguments[arg.name.value] = arg.value.value

        if MIXIN_FROM_NAME not in arguments or MIXIN_IMPORT_NAME not in arguments:
            msg = "Required arguments ({}, {}) not found."
            raise ParsingError(msg.format(MIXIN_FROM_NAME, MIXIN_IMPORT_NAME))
        return arguments

    def _parse_field_selection_set_types(
        self,
        selection_set: Optional[SelectionSetNode],
        field_context: FieldContext,
        extra_bases: Optional[list[str]] = None,
    ) -> list[ast.ClassDef]:
        if selection_set:
            generated_classes = []
            typename_values = self._get_typename_values(field_context)
            for related_class_data in field_context.related_classes:
                generated_classes.extend(
                    self._parse_type_definition(
                        class_name=related_class_data.class_name,
                        type_name=related_class_data.type_name,
                        selection_set=selection_set,
                        add_typename=field_context.abstract_type,
                        extra_bases=extra_bases,
                        typename_values=typename_values[related_class_data.type_name],
                    )
                )
            return generated_classes
        return []

    def _get_typename_values(self, field_context: FieldContext) -> dict[str, list[str]]:
        types_names = [
            related_class_data.type_name
            for related_class_data in field_context.related_classes
        ]
        result = {name: [name] for name in types_names}

        schema_types = [self.schema.type_map[n] for n in types_names]
        abstract_type = next(filter(is_abstract_type, schema_types), None)
        abstract_type = cast(GraphQLAbstractType, abstract_type)
        if not abstract_type:
            return result

        possible_types = self.schema.get_possible_types(abstract_type)
        possible_types_names = [t.name for t in possible_types]
        types_without_class = list(set(possible_types_names) - set(types_names))

        result[abstract_type.name].extend(types_without_class)
        return result

    def _add_enums_scalars_fragments_imports(self):
        if self._used_enums:
            self._imports.append(
                generate_import_from(self._used_enums, self.enums_module_name, 1)
            )

        for scalar_name in self._used_scalars:
            scalar_data = self.custom_scalars[scalar_name]
            self._imports.extend(generate_scalar_imports(scalar_data))

        if (
            isinstance(self.operation_definition, OperationDefinitionNode)
            and self._fragments_used_as_mixins
            and self.fragments_module_name
        ):
            self._imports.append(
                generate_import_from(
                    [
                        str_to_pascal_case(f)
                        for f in sorted(self._fragments_used_as_mixins)
                    ],
                    self.fragments_module_name,
                    1,
                )
            )

    def _get_all_related_fragments(self) -> set[str]:
        fragments_names: set[str] = self._fragments_used_as_mixins.copy()
        for fragment_name in self._fragments_used_as_mixins:
            fragment_def = self.fragments_definitions[fragment_name]
            fragments_names = fragments_names.union(
                self._get_fragments_names(fragment_def.selection_set)
            )
        return fragments_names.union(self._unpacked_fragments)

    def _get_fragments_names(self, selection_set: SelectionSetNode) -> set[str]:
        names: set[str] = set()
        for node in selection_set.selections:
            if isinstance(node, FragmentSpreadNode):
                name = node.name.value
                names.add(name)
                names = names.union(
                    self._get_fragments_names(
                        self.fragments_definitions[name].selection_set
                    )
                )
            elif (
                isinstance(node, (FieldNode, InlineFragmentNode)) and node.selection_set
            ):
                names = names.union(self._get_fragments_names(node.selection_set))
        return names

    def _get_node_without_mixin_directive(self, node: Node) -> Node:
        class RemoveMixinVisitor(Visitor):
            @staticmethod
            def enter_directive(node: DirectiveNode, *_args: Any) -> Any:
                # Removes @mixin wherever it is used (fields, fragment definitions).
                # visit() builds new parent nodes instead of mutating the given ones.
                return REMOVE if node.name.value == MIXIN_NAME else None

        return visit(node, RemoveMixinVisitor())
