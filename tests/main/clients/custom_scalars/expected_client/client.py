from datetime import datetime
from typing import Any

from .async_base_client import AsyncBaseClient
from .custom_scalars import Code, serialize_code
from .get_a import GetA
from .input_types import TestInput


def gql(q: str) -> str:
    return q


class Client(AsyncBaseClient):
    async def get_a(
        self,
        date: datetime,
        code: Code,
        id: int,
        input: TestInput,
        other: Any,
        builtin: int,
        **kwargs: Any,
    ) -> GetA:
        query = gql("""
            query getA($date: DATETIME!, $code: CODE!, $id: CUSTOMID!, $input: TestInput!, $other: NOTMAPPED!, $builtin: ID!) {
              testQuery(
                date: $date
                code: $code
                id: $id
                input: $input
                other: $other
                builtin: $builtin
              ) {
                date
                code
                id
                other
                builtin
              }
            }
            """)
        variables: dict[str, object] = {
            "date": date,
            "code": serialize_code(code),
            "id": id,
            "input": input,
            "other": other,
            "builtin": builtin,
        }
        response = await self.execute(
            query=query, operation_name="getA", variables=variables, **kwargs
        )
        data = self.get_data(response)
        return GetA.model_validate(data)
