import ast
from copy import deepcopy
from typing import Optional, Union, cast

from graphql import OperationDefinitionNode, OperationType

from ..codegen import (
    generate_ann_assign,
    generate_arg,
    generate_arguments,
    generate_assign,
    generate_async_for,
    generate_async_method_definition,
    generate_attribute,
    generate_await,
    generate_call,
    generate_class_def,
    generate_comp,
    generate_constant,
    generate_dict,
    generate_expr,
    generate_import_from,
    generate_keyword,
    generate_list,
    generate_list_comp,
    generate_method_definition,
    generate_module,
    generate_name,
    generate_return,
    generate_subscript,
    generate_tuple,
    generate_yield,
)
from ..exceptions import NotSupported
from ..plugins.manager import PluginManager
from .arguments import ArgumentsGenerator
from .constants import (
    ANY,
    ASYNC_ITERATOR,
    BASE_GRAPHQL_FIELD_CLASS_NAME,
    BASE_OPERATION_FILE_PATH,
    COLLECTIONS_ABC_MODULE,
    DICT,
    DOCUMENT_NODE,
    GRAPHQL_MODULE,
    KWARGS_NAMES,
    LIST,
    MODEL_VALIDATE_METHOD,
    NAME_NODE,
    NAMED_TYPE_NODE,
    OPERATION_DEFINITION_NODE,
    OPERATION_TYPE,
    OPTIONAL,
    PRINT_AST,
    SELECTION_NODE,
    SELECTION_SET_NODE,
    TUPLE,
    TYPING_MODULE,
    UNION,
    UNSET_IMPORT,
    UPLOAD_IMPORT,
    VARIABLE_DEFINITION_NODE,
    VARIABLE_NODE,
)
from .scalars import ScalarData, generate_scalar_imports


class ClientGenerator:
    def __init__(
        self,
        base_client_import: ast.ImportFrom,
        arguments_generator: ArgumentsGenerator,
        name: str = "Client",
        base_client: str = "AsyncBaseClient",
        enums_module_name: str = "enums",
        input_types_module_name: str = "input_types",
        unset_import: ast.ImportFrom = UNSET_IMPORT,
        upload_import: Optional[ast.ImportFrom] = UPLOAD_IMPORT,
        custom_scalars: Optional[dict[str, ScalarData]] = None,
        plugin_manager: Optional[PluginManager] = None,
    ) -> None:
        self.name = name
        self.enums_module_name = enums_module_name
        self.input_types_module_name = input_types_module_name
        self.plugin_manager = plugin_manager
        self.custom_scalars = custom_scalars if custom_scalars else {}
        self.arguments_generator = arguments_generator

        self._imports: list[Union[ast.ImportFrom, ast.Import]] = []
        self._add_import(
            generate_import_from(
                [
                    OPTIONAL,
                    ANY,
                    UNION,
                ],
                TYPING_MODULE,
            )
        )
        self._add_import(
            generate_import_from(
                [
                    ASYNC_ITERATOR,
                ],
                COLLECTIONS_ABC_MODULE,
            ),
        )
        self._add_import(base_client_import)
        self._add_import(unset_import)
        if upload_import is not None:
            self._add_import(upload_import)

        self._class_def = generate_class_def(name=name, base_names=[base_client])
        self._gql_func_name = "gql"
        self._operation_str_variable = "query"
        self._variables_dict_variable = "variables"
        self._response_variable = "response"
        self._data_variable = "data"

    def generate(self) -> ast.Module:
        """Generate module with class definition of graphql client."""
        if used_inputs := self.arguments_generator.get_used_inputs():
            self._add_import(
                generate_import_from(
                    names=used_inputs,
                    from_=self.input_types_module_name,
                    level=1,
                )
            )
        if used_enums := self.arguments_generator.get_used_enums():
            self._add_import(
                generate_import_from(
                    names=used_enums,
                    from_=self.enums_module_name,
                    level=1,
                )
            )
        for custom_scalar_name in self.arguments_generator.get_used_custom_scalars():
            scalar_data = self.custom_scalars[custom_scalar_name]
            for import_ in generate_scalar_imports(scalar_data):
                self._add_import(import_)

        gql_func = self._generate_gql_func()
        gql_func.lineno = len(self._imports) + 1
        if self.plugin_manager:
            gql_func = self.plugin_manager.generate_gql_function(gql_func)

        self._class_def.lineno = len(self._imports) + 3
        if not self._class_def.body:
            self._class_def.body.append(ast.Pass())
        if self.plugin_manager:
            self._class_def = self.plugin_manager.generate_client_class(self._class_def)

        module = generate_module(
            body=self._imports + [gql_func, self._class_def],
        )
        if self.plugin_manager:
            module = self.plugin_manager.generate_client_module(module)
        return module

    def add_method(
        self,
        definition: OperationDefinitionNode,
        name: str,
        return_type: str,
        return_type_module: str,
        operation_str: str,
        async_: bool = True,
    ):
        """Add method to client."""
        # Generated methods call these on `self`, so none may replace them.
        if name in ("execute", "execute_ws", "get_data"):
            name = f"{name}_"

        arguments, arguments_dict = self.arguments_generator.generate(
            definition.variable_definitions
        )

        variable_names = self.get_variable_names(arguments)

        operation_name = definition.name.value if definition.name else ""
        if definition.operation == OperationType.SUBSCRIPTION:
            if not async_:
                raise NotSupported(
                    "Subscriptions are only available when using async client."
                )
            method_def: Union[ast.FunctionDef, ast.AsyncFunctionDef] = (
                self._generate_subscription_method_def(
                    name=name,
                    operation_name=operation_name,
                    return_type=return_type,
                    arguments=arguments,
                    arguments_dict=arguments_dict,
                    operation_str=operation_str,
                    variable_names=variable_names,
                )
            )
        elif async_:
            method_def = self._generate_async_method(
                name=name,
                return_type=return_type,
                arguments=arguments,
                arguments_dict=arguments_dict,
                operation_str=operation_str,
                operation_name=operation_name,
                variable_names=variable_names,
            )
        else:
            method_def = self._generate_method(
                name=name,
                return_type=return_type,
                arguments=arguments,
                arguments_dict=arguments_dict,
                operation_str=operation_str,
                operation_name=operation_name,
                variable_names=variable_names,
            )

        method_def.lineno = len(self._class_def.body) + 1
        if self.plugin_manager:
            method_def = self.plugin_manager.generate_client_method(
                method_def, operation_definition=definition
            )

        self._class_def.body.append(method_def)
        self._add_import(
            generate_import_from(names=[return_type], from_=return_type_module, level=1)
        )

    def create_combine_variables_method(self):
        method_body = [
            generate_assign(
                targets=["variables_types_combined"],
                value=generate_dict(),
            ),
            generate_assign(
                targets=["processed_variables_combined"],
                value=generate_dict(),
            ),
            ast.For(
                target=generate_name("field"),
                iter=generate_name("fields"),
                body=[
                    generate_assign(
                        targets=["formatted_variables"],
                        value=generate_call(
                            func=generate_name("field.get_formatted_variables")
                        ),
                    ),
                    generate_expr(
                        value=generate_call(
                            func=generate_attribute(
                                value=generate_name("variables_types_combined"),
                                attr="update",
                            ),
                            args=[
                                ast.DictComp(
                                    key=generate_name("k"),
                                    value=generate_name('v["type"]'),
                                    generators=[
                                        generate_comp(
                                            target="k, v",
                                            iter_="formatted_variables.items()",
                                        )
                                    ],
                                )
                            ],
                        )
                    ),
                    generate_expr(
                        value=generate_call(
                            func=generate_attribute(
                                value=generate_name("processed_variables_combined"),
                                attr="update",
                            ),
                            args=[
                                ast.DictComp(
                                    key=generate_name("k"),
                                    value=generate_name('v["value"]'),
                                    generators=[
                                        generate_comp(
                                            target="k, v",
                                            iter_="formatted_variables.items()",
                                        )
                                    ],
                                )
                            ],
                        )
                    ),
                ],
                orelse=[],
                lineno=1,
            ),
            generate_return(
                value=generate_dict(
                    keys=[generate_constant("types"), generate_constant("values")],
                    values=[
                        generate_name("variables_types_combined"),
                        generate_name("processed_variables_combined"),
                    ],
                )
            ),
        ]

        args = generate_arguments(
            args=[
                generate_arg("self"),
                generate_arg(
                    name="fields",
                    annotation=generate_subscript(
                        generate_name(TUPLE),
                        generate_tuple(
                            [
                                generate_name("GraphQLField"),
                                generate_name("..."),
                            ]
                        ),
                    ),
                ),
            ],
        )

        returns = generate_subscript(
            generate_name(DICT),
            generate_tuple(
                [
                    generate_name("str"),
                    generate_subscript(
                        generate_name(DICT),
                        generate_tuple([generate_name("str"), generate_name("Any")]),
                    ),
                ]
            ),
        )

        method_def = generate_method_definition(
            name="_combine_variables",
            arguments=args,
            body=cast(list[ast.stmt], method_body),
            decorator_list=[],
            return_type=returns,
        )

        return method_def

    def create_build_variable_definitions_method(self):
        method_body = [
            generate_return(
                value=generate_list_comp(
                    elt=generate_call(
                        func=generate_name("VariableDefinitionNode"),
                        keywords=[
                            generate_keyword(
                                arg="variable",
                                value=generate_call(
                                    func=generate_name("VariableNode"),
                                    keywords=[
                                        generate_keyword(
                                            arg="name",
                                            value=generate_call(
                                                func=generate_name("NameNode"),
                                                keywords=[
                                                    generate_keyword(
                                                        arg="value",
                                                        value=generate_name("var_name"),
                                                    )
                                                ],
                                            ),
                                        )
                                    ],
                                ),
                            ),
                            generate_keyword(
                                arg="type",
                                value=generate_call(
                                    func=generate_name("NamedTypeNode"),
                                    keywords=[
                                        generate_keyword(
                                            arg="name",
                                            value=generate_call(
                                                func=generate_name("NameNode"),
                                                keywords=[
                                                    generate_keyword(
                                                        arg="value",
                                                        value=generate_name(
                                                            "var_value",
                                                        ),
                                                    )
                                                ],
                                            ),
                                        )
                                    ],
                                ),
                            ),
                        ],
                    ),
                    generators=[
                        generate_comp(
                            target="var_name, var_value",
                            iter_="variables_types_combined.items()",
                        )
                    ],
                )
            )
        ]
        return generate_method_definition(
            name="_build_variable_definitions",
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg(
                        "variables_types_combined",
                        annotation=generate_subscript(
                            generate_name(DICT),
                            generate_tuple(
                                [
                                    generate_name("str"),
                                    generate_name("str"),
                                ]
                            ),
                        ),
                    ),
                ]
            ),
            body=cast(list[ast.stmt], method_body),
            return_type=generate_subscript(
                generate_name("list"), generate_name("VariableDefinitionNode")
            ),
        )

    def create_build_operation_ast_method(self):
        keywords = [
            generate_keyword(
                arg="definitions",
                value=generate_list(
                    elements=[
                        generate_call(
                            func=generate_name("OperationDefinitionNode"),
                            keywords=[
                                generate_keyword(
                                    arg="operation",
                                    value=generate_name("operation_type"),
                                ),
                                generate_keyword(
                                    arg="name",
                                    value=generate_call(
                                        func=generate_name("NameNode"),
                                        keywords=[
                                            generate_keyword(
                                                arg="value",
                                                value=generate_name(
                                                    "operation_name",
                                                ),
                                            )
                                        ],
                                    ),
                                ),
                                generate_keyword(
                                    arg="variable_definitions",
                                    value=generate_name(
                                        "variable_definitions",
                                    ),
                                ),
                                generate_keyword(
                                    arg="selection_set",
                                    value=generate_call(
                                        func=generate_name(
                                            "SelectionSetNode",
                                        ),
                                        keywords=[
                                            generate_keyword(
                                                arg="selections",
                                                value=generate_name("selections"),
                                            )
                                        ],
                                    ),
                                ),
                            ],
                        )
                    ]
                ),
            )
        ]
        method_body = [
            generate_return(
                value=generate_call(
                    func=generate_name("DocumentNode"),
                    keywords=keywords,
                )
            )
        ]
        return generate_method_definition(
            name="_build_operation_ast",
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg(
                        "selections",
                        annotation=generate_subscript(
                            generate_name(LIST),
                            generate_name(SELECTION_NODE),
                        ),
                    ),
                    generate_arg(
                        "operation_type",
                        annotation=generate_name("OperationType"),
                    ),
                    generate_arg("operation_name", annotation=generate_name("str")),
                    generate_arg(
                        "variable_definitions",
                        annotation=generate_subscript(
                            generate_name("list"),
                            generate_name("VariableDefinitionNode"),
                        ),
                    ),
                ]
            ),
            body=cast(list[ast.stmt], method_body),
            return_type=generate_name("DocumentNode"),
        )

    def create_execute_custom_operation_method(self, async_client: bool):
        execute_call = generate_call(
            func=generate_attribute(value=generate_name("self"), attr="execute"),
            args=[
                generate_call(
                    func=generate_name("print_ast"),
                    args=[generate_name("operation_ast")],
                )
            ],
            keywords=[
                generate_keyword(
                    arg="variables", value=generate_name('combined_variables["values"]')
                ),
                generate_keyword(
                    arg="operation_name", value=generate_name("operation_name")
                ),
            ],
        )
        response_value = (
            generate_await(value=execute_call) if async_client else execute_call
        )

        method_body = [
            generate_assign(
                targets=["selections"],
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"), attr="_build_selection_set"
                    ),
                    args=[generate_name("fields")],
                ),
            ),
            ast.Assign(
                targets=[generate_name("combined_variables")],
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"), attr="_combine_variables"
                    ),
                    args=[generate_name("fields")],
                ),
                lineno=1,
            ),
            generate_assign(
                targets=["variable_definitions"],
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"), attr="_build_variable_definitions"
                    ),
                    args=[generate_name('combined_variables["types"]')],
                ),
            ),
            generate_assign(
                targets=["operation_ast"],
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"), attr="_build_operation_ast"
                    ),
                    args=[
                        generate_name("selections"),
                        generate_name("operation_type"),
                        generate_name("operation_name"),
                        generate_name("variable_definitions"),
                    ],
                ),
            ),
            generate_assign(targets=["response"], value=response_value),
            generate_return(
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"), attr="get_data"
                    ),
                    args=[generate_name("response")],
                )
            ),
        ]

        method_definition = (
            generate_async_method_definition
            if async_client
            else generate_method_definition
        )

        return method_definition(
            name="execute_custom_operation",
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg("*fields", annotation=generate_name("GraphQLField")),
                    generate_arg(
                        "operation_type", annotation=generate_name("OperationType")
                    ),
                    generate_arg("operation_name", annotation=generate_name("str")),
                ]
            ),
            body=cast(list[ast.stmt], method_body),
            return_type=generate_subscript(
                generate_name(DICT),
                generate_tuple([generate_name("str"), generate_name("Any")]),
            ),
        )

    def create_build_selection_set(self):
        return generate_method_definition(
            name="_build_selection_set",
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg(
                        "fields",
                        annotation=generate_subscript(
                            generate_name("tuple"),
                            generate_tuple(
                                [
                                    generate_name("GraphQLField"),
                                    generate_name("..."),
                                ]
                            ),
                        ),
                    ),
                ]
            ),
            body=[
                generate_return(
                    value=generate_list_comp(
                        elt=generate_call(
                            func=generate_attribute(
                                value=generate_name(
                                    "field",
                                ),
                                attr="to_ast",
                            ),
                            args=[generate_name("idx")],
                        ),
                        generators=[
                            generate_comp(
                                target="idx, field",
                                iter_="enumerate(fields)",
                            )
                        ],
                    ),
                ),
            ],
            return_type=generate_subscript(
                generate_name(LIST),
                generate_name(SELECTION_NODE),
            ),
        )

    def add_execute_custom_operation_method(self, async_client: bool):
        self._add_import(
            generate_import_from(
                [
                    DOCUMENT_NODE,
                    OPERATION_DEFINITION_NODE,
                    NAME_NODE,
                    SELECTION_SET_NODE,
                    PRINT_AST,
                    VARIABLE_DEFINITION_NODE,
                    VARIABLE_NODE,
                    NAMED_TYPE_NODE,
                    SELECTION_NODE,
                ],
                GRAPHQL_MODULE,
            )
        )
        self._add_import(
            generate_import_from(
                [BASE_GRAPHQL_FIELD_CLASS_NAME], BASE_OPERATION_FILE_PATH.stem, level=1
            )
        )
        self._add_import(generate_import_from([ANY], "typing"))

        self._class_def.body.append(
            self.create_execute_custom_operation_method(async_client)
        )
        self._class_def.body.append(self.create_combine_variables_method())
        self._class_def.body.append(self.create_build_variable_definitions_method())
        self._class_def.body.append(self.create_build_operation_ast_method())
        self._class_def.body.append(self.create_build_selection_set())

    def create_custom_operation_method(
        self,
        name: str,
        operation_type: str,
        async_client: bool,
    ):
        self._add_import(
            generate_import_from(
                [
                    OPERATION_TYPE,
                ],
                GRAPHQL_MODULE,
            )
        )
        if async_client:
            def_query = self._create_async_operation_method(name, operation_type)
        else:
            def_query = self._create_sync_operation_method(name, operation_type)
        self._class_def.body.append(def_query)

    def _create_sync_operation_method(self, name: str, operation_type: str):
        body_return = generate_return(
            value=generate_call(
                func=generate_attribute(
                    value=generate_name("self"),
                    attr="execute_custom_operation",
                ),
                args=[
                    generate_name("*fields"),
                ],
                keywords=[
                    generate_keyword(
                        arg="operation_type",
                        value=generate_attribute(
                            value=generate_name("OperationType"),
                            attr=operation_type,
                        ),
                    ),
                    generate_keyword(
                        arg="operation_name", value=generate_name("operation_name")
                    ),
                ],
            )
        )

        def_query = generate_method_definition(
            name=name,
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg("*fields", annotation=generate_name("GraphQLField")),
                    generate_arg("operation_name", annotation=generate_name("str")),
                ],
            ),
            body=[body_return],
            return_type=generate_subscript(
                generate_name(DICT),
                generate_tuple([generate_name("str"), generate_name("Any")]),
            ),
        )
        return def_query

    def _create_async_operation_method(self, name: str, operation_type: str):
        body_return = generate_return(
            value=generate_await(
                value=generate_call(
                    func=generate_attribute(
                        value=generate_name("self"),
                        attr="execute_custom_operation",
                    ),
                    args=[
                        generate_name("*fields"),
                    ],
                    keywords=[
                        generate_keyword(
                            arg="operation_type",
                            value=generate_attribute(
                                value=generate_name("OperationType"),
                                attr=operation_type,
                            ),
                        ),
                        generate_keyword(
                            arg="operation_name", value=generate_name("operation_name")
                        ),
                    ],
                )
            )
        )
        async_def_query = generate_async_method_definition(
            name=name,
            arguments=generate_arguments(
                args=[
                    generate_arg("self"),
                    generate_arg("*fields", annotation=generate_name("GraphQLField")),
                    generate_arg("operation_name", annotation=generate_name("str")),
                ],
            ),
            body=[body_return],
            return_type=generate_subscript(
                generate_name(DICT),
                generate_tuple([generate_name("str"), generate_name("Any")]),
            ),
        )
        return async_def_query

    def get_variable_names(self, arguments: ast.arguments) -> dict[str, str]:
        mapped_variable_names = [
            self._operation_str_variable,
            self._variables_dict_variable,
            self._response_variable,
            self._data_variable,
        ]
        variable_names = {}
        argument_names = set(arg.arg for arg in arguments.args)

        for variable in mapped_variable_names:
            variable_names[variable] = (
                f"_{variable}" if variable in argument_names else variable
            )

        return variable_names

    def _add_import(self, import_: Optional[ast.ImportFrom] = None):
        if not import_:
            return
        # Shared module-level nodes (UNSET_IMPORT, UPLOAD_IMPORT, ...) must never
        # reach a generated module: plugins rewrite imports in place, which would
        # otherwise corrupt the constant for every later run in this process.
        import_ = deepcopy(import_)
        if self.plugin_manager:
            import_ = self.plugin_manager.generate_client_import(import_)
        if import_.names and import_.module:
            self._imports.append(import_)

    def _generate_subscription_method_def(
        self,
        name: str,
        operation_name: str,
        return_type: str,
        arguments: ast.arguments,
        arguments_dict: ast.Dict,
        operation_str: str,
        variable_names: dict[str, str],
    ) -> ast.AsyncFunctionDef:
        return generate_async_method_definition(
            name=name,
            arguments=arguments,
            return_type=generate_subscript(
                value=generate_name(ASYNC_ITERATOR), slice_=generate_name(return_type)
            ),
            body=[
                self._generate_operation_str_assign(variable_names, operation_str, 1),
                self._generate_variables_assign(variable_names, arguments_dict, 2),
                self._generate_async_generator_loop(
                    variable_names, operation_name, return_type, 3
                ),
            ],
        )

    def _generate_async_method(
        self,
        name: str,
        return_type: str,
        arguments: ast.arguments,
        arguments_dict: ast.Dict,
        operation_str: str,
        operation_name: str,
        variable_names: dict[str, str],
    ) -> ast.AsyncFunctionDef:
        return generate_async_method_definition(
            name=name,
            arguments=arguments,
            return_type=generate_name(return_type),
            body=[
                self._generate_operation_str_assign(variable_names, operation_str, 1),
                self._generate_variables_assign(variable_names, arguments_dict, 2),
                self._generate_async_response_assign(variable_names, operation_name, 3),
                self._generate_data_retrieval(variable_names),
                self._generate_return_parsed_obj(variable_names, return_type),
            ],
        )

    def _generate_method(
        self,
        name: str,
        return_type: str,
        arguments: ast.arguments,
        arguments_dict: ast.Dict,
        operation_str: str,
        operation_name: str,
        variable_names: dict[str, str],
    ) -> ast.FunctionDef:
        return generate_method_definition(
            name=name,
            arguments=arguments,
            return_type=generate_name(return_type),
            body=[
                self._generate_operation_str_assign(variable_names, operation_str, 1),
                self._generate_variables_assign(variable_names, arguments_dict, 2),
                self._generate_response_assign(variable_names, operation_name, 3),
                self._generate_data_retrieval(variable_names),
                self._generate_return_parsed_obj(variable_names, return_type),
            ],
        )

    def _generate_operation_str_assign(
        self, variable_names: dict[str, str], operation_str: str, lineno: int = 1
    ) -> ast.Assign:
        return generate_assign(
            targets=[variable_names[self._operation_str_variable]],
            value=generate_call(
                func=generate_name(self._gql_func_name),
                args=[
                    [generate_constant(l + "\n") for l in operation_str.splitlines()]  # noqa: E741
                ],
            ),
            lineno=lineno,
        )

    def _generate_variables_assign(
        self, variable_names: dict[str, str], arguments_dict: ast.Dict, lineno: int = 1
    ) -> ast.AnnAssign:
        return generate_ann_assign(
            target=generate_name(variable_names[self._variables_dict_variable]),
            annotation=generate_subscript(
                generate_name(DICT),
                generate_tuple([generate_name("str"), generate_name("object")]),
            ),
            value=arguments_dict,
            lineno=lineno,
        )

    def _generate_async_response_assign(
        self, variable_names: dict[str, str], operation_name: str, lineno: int = 1
    ) -> ast.Assign:
        return generate_assign(
            targets=[variable_names[self._response_variable]],
            value=generate_await(
                self._generate_execute_call(variable_names, operation_name)
            ),
            lineno=lineno,
        )

    def _generate_response_assign(
        self,
        variable_names: dict[str, str],
        operation_name: str,
        lineno: int = 1,
    ) -> ast.Assign:
        return generate_assign(
            targets=[variable_names[self._response_variable]],
            value=self._generate_execute_call(variable_names, operation_name),
            lineno=lineno,
        )

    def _generate_execute_call(
        self, variable_names: dict[str, str], operation_name: str
    ) -> ast.Call:
        return generate_call(
            func=generate_attribute(generate_name("self"), "execute"),
            keywords=[
                generate_keyword(
                    value=generate_name(variable_names[self._operation_str_variable]),
                    arg="query",
                ),
                generate_keyword(
                    value=generate_constant(operation_name), arg="operation_name"
                ),
                generate_keyword(
                    value=generate_name(variable_names[self._variables_dict_variable]),
                    arg="variables",
                ),
                generate_keyword(value=generate_name(KWARGS_NAMES)),
            ],
        )

    def _generate_data_retrieval(self, variable_names: dict[str, str]) -> ast.Assign:
        return generate_assign(
            targets=[variable_names[self._data_variable]],
            value=generate_call(
                func=generate_attribute(value=generate_name("self"), attr="get_data"),
                args=[generate_name(variable_names[self._response_variable])],
            ),
        )

    def _generate_return_parsed_obj(
        self, variable_names: dict[str, str], return_type: str
    ) -> ast.Return:
        return generate_return(
            generate_call(
                func=generate_attribute(
                    generate_name(return_type), MODEL_VALIDATE_METHOD
                ),
                args=[generate_name(variable_names[self._data_variable])],
            )
        )

    def _generate_async_generator_loop(
        self,
        variable_names: dict[str, str],
        operation_name: str,
        return_type: str,
        lineno: int = 1,
    ) -> ast.AsyncFor:
        return generate_async_for(
            target=generate_name(variable_names[self._data_variable]),
            iter_=generate_call(
                func=generate_attribute(value=generate_name("self"), attr="execute_ws"),
                keywords=[
                    generate_keyword(
                        value=generate_name(
                            variable_names[self._operation_str_variable]
                        ),
                        arg="query",
                    ),
                    generate_keyword(
                        value=generate_constant(operation_name), arg="operation_name"
                    ),
                    generate_keyword(
                        value=generate_name(
                            variable_names[self._variables_dict_variable]
                        ),
                        arg="variables",
                    ),
                    generate_keyword(value=generate_name(KWARGS_NAMES)),
                ],
            ),
            body=[self._generate_yield_parsed_obj(variable_names, return_type)],
            lineno=lineno,
        )

    def _generate_yield_parsed_obj(
        self, variable_names: dict[str, str], return_type: str
    ) -> ast.Expr:
        return generate_expr(
            generate_yield(
                generate_call(
                    func=generate_attribute(
                        value=generate_name(return_type),
                        attr=MODEL_VALIDATE_METHOD,
                    ),
                    args=[generate_name(variable_names[self._data_variable])],
                )
            )
        )

    def _generate_gql_func(self) -> ast.FunctionDef:
        str_name = generate_name("str")
        arg = "q"
        return generate_method_definition(
            name=self._gql_func_name,
            arguments=generate_arguments([generate_arg(arg, str_name)]),
            return_type=str_name,
            body=[generate_return(generate_name(arg))],
        )
