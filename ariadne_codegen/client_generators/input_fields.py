import ast
from typing import Optional, cast

from graphql import (
    BooleanValueNode,
    ConstValueNode,
    EnumValueNode,
    FloatValueNode,
    GraphQLEnumType,
    GraphQLInputObjectType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLScalarType,
    InputValueDefinitionNode,
    IntValueNode,
    ListValueNode,
    NonNullTypeNode,
    NullValueNode,
    ObjectValueNode,
    StringValueNode,
)

from ..codegen import (
    generate_annotation_name,
    generate_attribute,
    generate_call,
    generate_constant,
    generate_dict,
    generate_keyword,
    generate_lambda,
    generate_list,
    generate_list_annotation,
    generate_name,
    generate_nullable_annotation,
    generate_subscript,
)
from ..exceptions import ParsingError
from ..utils import process_name
from .constants import (
    ANY,
    FIELD_CLASS,
    INPUT_SCALARS_MAP,
    MODEL_VALIDATE_METHOD,
    OPTIONAL,
    SIMPLE_TYPE_MAP,
)
from .scalars import ScalarData, generate_input_scalar_annotation
from .types import Annotation, CodegenInputFieldType


def parse_input_field_type(
    type_: CodegenInputFieldType,
    nullable: bool = True,
    custom_scalars: Optional[dict[str, ScalarData]] = None,
    multipart_uploads: bool = True,
) -> tuple[Annotation, str]:
    if isinstance(type_, GraphQLScalarType):
        # Custom scalars come first, so that a built-in scalar (e.g. ID) can be mapped.
        if custom_scalars and type_.name in custom_scalars:
            annotation = generate_input_scalar_annotation(custom_scalars[type_.name])
            if nullable:
                annotation = generate_nullable_annotation(annotation)
            return (annotation, type_.name)

        # Without multipart uploads there is no `Upload` class to annotate with,
        # so `Upload` is treated like any other scalar.
        scalars_map = INPUT_SCALARS_MAP if multipart_uploads else SIMPLE_TYPE_MAP
        if type_.name in scalars_map:
            return (
                generate_annotation_name(
                    name=scalars_map[type_.name], nullable=nullable
                ),
                "",
            )

        return generate_annotation_name(name=ANY, nullable=nullable), ""

    if isinstance(type_, GraphQLInputObjectType):
        return (
            generate_annotation_name(name='"' + type_.name + '"', nullable=nullable),
            type_.name,
        )

    if isinstance(type_, GraphQLEnumType):
        return (
            generate_annotation_name(name=type_.name, nullable=nullable),
            type_.name,
        )

    if isinstance(type_, GraphQLList):
        slice_, type_name = parse_input_field_type(
            type_=type_.of_type,
            nullable=True,
            custom_scalars=custom_scalars,
            multipart_uploads=multipart_uploads,
        )
        return generate_list_annotation(slice_=slice_, nullable=nullable), type_name

    if isinstance(type_, GraphQLNonNull):
        return parse_input_field_type(
            type_=type_.of_type,
            nullable=False,
            custom_scalars=custom_scalars,
            multipart_uploads=multipart_uploads,
        )

    raise ParsingError("Invalid input field type.")


def parse_input_field_default_value(
    node: Optional[InputValueDefinitionNode],
    annotation: Annotation,
    field_type: str = "",
    enums_as_literals: bool = False,
) -> Optional[ast.expr]:
    if node and node.default_value:
        return parse_input_const_value_node(
            node=node.default_value,
            field_type=field_type,
            enums_as_literals=enums_as_literals,
        )

    if (node and not isinstance(node.type, NonNullTypeNode)) or (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == OPTIONAL
    ):
        return generate_constant(None)

    return None


def parse_input_const_value_node(
    node: ConstValueNode,
    field_type: str = "",
    nested_list=False,
    nested_object=False,
    enums_as_literals: bool = False,
) -> Optional[ast.expr]:
    if isinstance(node, IntValueNode):
        return generate_constant(int(node.value))

    if isinstance(node, FloatValueNode):
        return generate_constant(float(node.value))

    if isinstance(node, StringValueNode):
        return generate_constant(node.value)

    if isinstance(node, BooleanValueNode):
        return generate_constant(bool(node.value))

    if isinstance(node, NullValueNode):
        return generate_constant(None)

    if isinstance(node, EnumValueNode):
        return _parse_enum_default(node, field_type, enums_as_literals)

    if isinstance(node, ListValueNode):
        list_ = generate_list(
            cast(
                list[ast.expr],
                [
                    parse_input_const_value_node(
                        node=v,
                        field_type=field_type,
                        nested_object=nested_object,
                        nested_list=True,
                        enums_as_literals=enums_as_literals,
                    )
                    for v in node.values
                ],
            )
        )
        if not nested_list:
            return generate_call(
                func=generate_name(FIELD_CLASS),
                keywords=[
                    generate_keyword(
                        value=generate_lambda(body=list_), arg="default_factory"
                    )
                ],
            )
        return list_

    if isinstance(node, ObjectValueNode):
        dict_ = generate_dict(
            keys=[generate_constant(f.name.value) for f in node.fields],
            values=cast(
                list[ast.expr],
                [
                    parse_input_const_value_node(
                        node=f.value,
                        field_type=field_type,
                        nested_object=True,
                        nested_list=True,
                        enums_as_literals=enums_as_literals,
                    )
                    for f in node.fields
                ],
            ),
        )
        if not nested_object:
            return generate_call(
                func=generate_name(FIELD_CLASS),
                keywords=[
                    generate_keyword(
                        value=generate_lambda(
                            body=generate_call(
                                func=generate_attribute(
                                    value=generate_subscript(
                                        value=generate_call(
                                            func=generate_name("globals")
                                        ),
                                        slice_=generate_constant(field_type),
                                    ),
                                    attr=MODEL_VALIDATE_METHOD,
                                ),
                                args=[dict_],
                            )
                        ),
                        arg="default_factory",
                    )
                ],
            )
        return dict_

    return None


def _parse_enum_default(
    node: EnumValueNode, field_type: str, enums_as_literals: bool
) -> ast.expr:
    if enums_as_literals:
        # Literal aliases have no members to reference; their values are plain
        # strings, and the GraphQL name is the string on the wire.
        return generate_constant(node.value)
    member_name = process_name(node.value, convert_to_snake_case=False)
    return generate_name(f"{field_type}.{member_name}")
