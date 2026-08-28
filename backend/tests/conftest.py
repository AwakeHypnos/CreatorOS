"""CreatorOS 后端测试夹具。"""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from creatoros.bootstrap.api import app
from creatoros.infrastructure.database import Base, get_session


@pytest.fixture
def session_factory():
    """创建每个测试独享的内存数据库会话工厂。"""

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)


@pytest.fixture
def client(session_factory) -> Generator[TestClient, None, None]:
    """覆盖请求会话，使 API 测试不接触本地开发数据库。"""

    def override_session() -> Generator[Session, None, None]:
        """向单个测试请求提供内存数据库会话。"""

        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
