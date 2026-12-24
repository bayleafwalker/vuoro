from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.accepted import Accepted
from ...models.invocation import Invocation
from ...models.refused import Refused
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    body: Invocation,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
    x_request_id: str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    headers["x-vuoro-client-protocol"] = x_vuoro_client_protocol

    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    if not isinstance(x_request_id, Unset):
        headers["x-request-id"] = x_request_id

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/strict/v1/invoke",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Accepted | Refused | None:
    if response.status_code == 200:
        response_200 = Accepted.from_dict(response.json())

        return response_200

    if response.status_code == 400:
        response_400 = Refused.from_dict(response.json())

        return response_400

    if response.status_code == 401:
        response_401 = Refused.from_dict(response.json())

        return response_401

    if response.status_code == 403:
        response_403 = Refused.from_dict(response.json())

        return response_403

    if response.status_code == 404:
        response_404 = Refused.from_dict(response.json())

        return response_404

    if response.status_code == 409:
        response_409 = Refused.from_dict(response.json())

        return response_409

    if response.status_code == 410:
        response_410 = Refused.from_dict(response.json())

        return response_410

    if response.status_code == 413:
        response_413 = Refused.from_dict(response.json())

        return response_413

    if response.status_code == 422:
        response_422 = Refused.from_dict(response.json())

        return response_422

    if response.status_code == 429:
        response_429 = Refused.from_dict(response.json())

        return response_429

    if response.status_code == 500:
        response_500 = Refused.from_dict(response.json())

        return response_500

    if response.status_code == 501:
        response_501 = Refused.from_dict(response.json())

        return response_501

    if response.status_code == 503:
        response_503 = Refused.from_dict(response.json())

        return response_503

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Response[Accepted | Refused]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient | Client,
    body: Invocation,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
    x_request_id: str | Unset = UNSET,
) -> Response[Accepted | Refused]:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):
        x_request_id (str | Unset):
        body (Invocation):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Accepted | Refused]
    """

    kwargs = _get_kwargs(
        body=body,
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
        x_request_id=x_request_id,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient | Client,
    body: Invocation,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
    x_request_id: str | Unset = UNSET,
) -> Accepted | Refused | None:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):
        x_request_id (str | Unset):
        body (Invocation):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Accepted | Refused
    """

    return sync_detailed(
        client=client,
        body=body,
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
        x_request_id=x_request_id,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient | Client,
    body: Invocation,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
    x_request_id: str | Unset = UNSET,
) -> Response[Accepted | Refused]:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):
        x_request_id (str | Unset):
        body (Invocation):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Accepted | Refused]
    """

    kwargs = _get_kwargs(
        body=body,
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
        x_request_id=x_request_id,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient | Client,
    body: Invocation,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
    x_request_id: str | Unset = UNSET,
) -> Accepted | Refused | None:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):
        x_request_id (str | Unset):
        body (Invocation):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Accepted | Refused
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
            x_vuoro_client_protocol=x_vuoro_client_protocol,
            authorization=authorization,
            x_request_id=x_request_id,
        )
    ).parsed
