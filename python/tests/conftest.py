import asyncio

import httpx
import pytest

from catalog_demo.catalog import create_catalog_service
from catalog_demo.profile import load_profile
from catalog_demo.server import create_app

ENV = {'DATA_MODE': 'mock', 'EMBEDDING_PROVIDER': 'local', 'PROFILE': 'masters-pharma'}


@pytest.fixture(scope='session')
def masters():
    return load_profile('masters-pharma')


@pytest.fixture(scope='session')
def northwind():
    return load_profile('northwind-outdoor')


@pytest.fixture(scope='session')
def svc(masters):
    return asyncio.run(create_catalog_service(masters, ENV))


@pytest.fixture(scope='session')
def nw_svc(northwind):
    return asyncio.run(create_catalog_service(northwind, ENV))


@pytest.fixture(scope='session')
def app_bundle():
    return asyncio.run(create_app(ENV))


@pytest.fixture(scope='session')
def ux(app_bundle):
    return app_bundle['ux']


@pytest.fixture
async def http(app_bundle):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_bundle['app']), base_url='http://test') as c:
        yield c
