from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.handshake import Handshake
from ...models.refused import Refused
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    headers["x-vuoro-client-protocol"] = x_vuoro_client_protocol

    if not isinstance(authorization, Unset):
        headers["authorization"] = authorization

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/strict/v1/handshake",
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Handshake | Refused | None:
    if response.status_code == 200:
        response_200 = Handshake.from_dict(response.json())

        return response_200

    if response.status_code == 400:
        response_400 = Refused.from_dict(response.json())

        return response_400

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Response[Handshake | Refused]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient | Client,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
) -> Response[Handshake | Refused]:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Handshake | Refused]
    """

    kwargs = _get_kwargs(
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient | Client,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
) -> Handshake | Refused | None:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Handshake | Refused
    """

    return sync_detailed(
        client=client,
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient | Client,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
) -> Response[Handshake | Refused]:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Handshake | Refused]
    """

    kwargs = _get_kwargs(
        x_vuoro_client_protocol=x_vuoro_client_protocol,
        authorization=authorization,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient | Client,
    x_vuoro_client_protocol: str,
    authorization: str | Unset = UNSET,
) -> Handshake | Refused | None:
    """
    Args:
        x_vuoro_client_protocol (str):
        authorization (str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Handshake | Refused
    """

    return (
        await asyncio_detailed(
            client=client,
            x_vuoro_client_protocol=x_vuoro_client_protocol,
            authorization=authorization,
        )
    ).parsed
