import ast
from typing import Optional, cast

from graphql import (
    BooleanValueNode,
    ConstValueNode,
    EnumValueNode,
    FloatValueNode,
    GraphQLEnumType,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLList,
    GraphQLNonNull,
    GraphQLScalarType,
    IntValueNode,
    ListValueNode,
    NullValueNode,
    ObjectValueNode,
    StringValueNode,
    Undefined,
    ast_from_value,
    is_non_null_type,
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
    field: GraphQLInputField,
    annotation: Annotation,
    field_type: str = "",
) -> Optional[ast.expr]:
    default_node: Optional[ConstValueNode] = None
    if field.ast_node:
        default_node = field.ast_node.default_value

    # `0`, `False`, and `""` are valid defaults, so this cannot use truthiness.
    # Introspected fields have no SDL node; their default lives on `default_value`.
    if default_node is None and field.default_value is not Undefined:
        default_node = cast(
            Optional[ConstValueNode],
            ast_from_value(field.default_value, field.type),
        )

    if default_node is not None:
        return parse_input_const_value_node(default_node, field_type)

    if not is_non_null_type(field.type):
        return generate_constant(None)

    return None


def parse_input_const_value_node(
    node: ConstValueNode,
    field_type: str = "",
    nested_list=False,
    nested_object=False,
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
        member_name = process_name(node.value, convert_to_snake_case=False)
        return generate_name(f"{field_type}.{member_name}")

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
