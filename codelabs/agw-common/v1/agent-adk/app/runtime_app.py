# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Agent Runtime adapter exposing synchronous query and streaming stream_query."""

from __future__ import annotations

from collections.abc import AsyncIterator
from collections.abc import Iterator
import os
from typing import Any


class AgwRuntimeApp:
  """Cloudpickle-safe wrapper around agentplatform.frameworks.AdkApp.

  Only primitive constructor arguments are stored so the instance serializes
  cleanly during `client.runtimes.create(...)`. The ADK agent and AdkApp are
  constructed lazily inside `set_up()` on the managed runtime.
  """

  def __init__(
      self,
      *,
      agent_name: str | None = None,
      model: str | None = None,
      agent_role: str | None = None,
  ) -> None:
    self._agent_name = agent_name
    self._model = model
    self._agent_role = agent_role
    self._config: Any = None
    self._app: Any = None

  def set_up(self) -> None:
    """Initialize environment defaults, build the ADK agent, and wrap it."""
    # GOOGLE_GENAI_USE_ENTERPRISE replaces deprecated GOOGLE_GENAI_USE_VERTEXAI.
    os.environ.setdefault("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
    os.environ["AGW_RUNTIME"] = "agent-runtime"

    if self._agent_name:
      os.environ["AGENT_NAME"] = self._agent_name
    if self._model:
      os.environ["GEMINI_MODEL"] = self._model
    if self._agent_role:
      os.environ["AGENT_ROLE"] = self._agent_role

    from agentplatform.frameworks import AdkApp

    from app.agent import build_agent
    from app.config import AgentConfig

    self._config = AgentConfig.from_env()
    self._app = AdkApp(agent=build_agent(self._config))
    self._app.set_up()

  def _ensure_app(self) -> Any:
    if self._app is None:
      self.set_up()
    return self._app

  def register_operations(self) -> dict[str, list[str]]:
    """Declare sync, async, and streaming operations for Agent Runtime."""
    return {
        "": [
            "query",
            "get_session",
            "list_sessions",
            "create_session",
            "delete_session",
        ],
        "async": [
            "async_get_session",
            "async_list_sessions",
            "async_create_session",
            "async_delete_session",
        ],
        "stream": ["stream_query"],
        "async_stream": ["async_stream_query"],
    }

  def create_session(
      self, *, user_id: str, session_id: str | None = None, **kwargs: Any
  ) -> Any:
    """Create a session via the underlying AdkApp."""
    return self._ensure_app().create_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  def get_session(
      self, *, user_id: str, session_id: str, **kwargs: Any
  ) -> Any:
    """Fetch a session via the underlying AdkApp."""
    return self._ensure_app().get_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  def list_sessions(self, *, user_id: str, **kwargs: Any) -> Any:
    """List sessions via the underlying AdkApp."""
    return self._ensure_app().list_sessions(user_id=user_id, **kwargs)

  def delete_session(
      self, *, user_id: str, session_id: str, **kwargs: Any
  ) -> Any:
    """Delete a session via the underlying AdkApp."""
    return self._ensure_app().delete_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  async def async_create_session(
      self, *, user_id: str, session_id: str | None = None, **kwargs: Any
  ) -> Any:
    """Asynchronously create a session via the underlying AdkApp."""
    return await self._ensure_app().async_create_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  async def async_get_session(
      self, *, user_id: str, session_id: str, **kwargs: Any
  ) -> Any:
    """Asynchronously fetch a session via the underlying AdkApp."""
    return await self._ensure_app().async_get_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  async def async_list_sessions(self, *, user_id: str, **kwargs: Any) -> Any:
    """Asynchronously list sessions via the underlying AdkApp."""
    return await self._ensure_app().async_list_sessions(
        user_id=user_id, **kwargs
    )

  async def async_delete_session(
      self, *, user_id: str, session_id: str, **kwargs: Any
  ) -> Any:
    """Asynchronously delete a session via the underlying AdkApp."""
    return await self._ensure_app().async_delete_session(
        user_id=user_id, session_id=session_id, **kwargs
    )

  def stream_query(
      self,
      message: str | dict[str, Any],
      user_id: str = "lab-user",
      session_id: str | None = None,
      **kwargs: Any,
  ) -> Iterator[Any]:
    """Stream ADK events from the underlying AdkApp."""
    yield from self._ensure_app().stream_query(
        message=message, user_id=user_id, session_id=session_id, **kwargs
    )

  async def async_stream_query(
      self,
      message: str | dict[str, Any],
      user_id: str = "lab-user",
      session_id: str | None = None,
      **kwargs: Any,
  ) -> AsyncIterator[Any]:
    """Asynchronously stream ADK events from the underlying AdkApp."""
    async for event in self._ensure_app().async_stream_query(
        message=message, user_id=user_id, session_id=session_id, **kwargs
    ):
      yield event

  def query(
      self,
      message: str,
      user_id: str = "lab-user",
      session_id: str | None = None,
  ) -> dict[str, Any]:
    """Run a synchronous query and return concatenated non-thought text."""
    if self._app is None:
      self.set_up()
    chunks: list[str] = []
    for event in self._app.stream_query(
        message=message, user_id=user_id, session_id=session_id
    ):
      if not isinstance(event, dict):
        continue
      parts = (event.get("content") or {}).get("parts") or []
      for part in parts:
        if (
            isinstance(part, dict)
            and part.get("text")
            and not part.get("thought", False)
        ):
          chunks.append(part["text"])
    return {
        "output": "".join(chunks),
        "agent": self._config.agent_name,
        "runtime": self._config.runtime,
        "model": self._config.gemini_model,
    }
