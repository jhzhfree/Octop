"""Project discovery for the owner of a private Jira expert."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from octop.api.deps import current_user, get_server
from octop.infra.enterprise_assistant.jira import (
    JiraAccessDenied,
    JiraCallFailure,
    JiraProjectGrant,
    read_jira_project_directory,
)
from octop.infra.enterprise_assistant.jira_config import JiraConfigConflict, private_expert
from octop.infra.server import OctopServer
from octop.infra.users.identity import User

router = APIRouter()


class JiraProjectDirectory(BaseModel):
    status: Literal["ready", "unsupported", "unbound", "unavailable"]
    projects: list[JiraProjectGrant] = Field(default_factory=list)


@router.get(
    "/agents/{agent_id}/chat/jira-projects",
    summary="Discover Jira projects for the owner of a private expert",
    description="Reads current gateway grants for the signed-in expert owner. The response is never cached.",
)
async def jira_projects(
    agent_id: str,
    response: Response,
    user: User = Depends(current_user),
    server: OctopServer = Depends(get_server),
) -> JiraProjectDirectory:
    if server.services is None:
        raise HTTPException(503, "Control plane is unavailable")
    repos = server.services.repos
    expert = private_expert(repos, agent_id)
    if expert is None or expert.user_id != user.id:
        raise HTTPException(404, "Private expert not found")
    response.headers["Cache-Control"] = "no-store"
    try:
        projects = await read_jira_project_directory(repos, agent_id, user.id)
    except (JiraAccessDenied, JiraConfigConflict):
        return JiraProjectDirectory(status="unbound")
    except (JiraCallFailure, TimeoutError):
        return JiraProjectDirectory(status="unavailable")
    if projects is None:
        return JiraProjectDirectory(status="unsupported")
    return JiraProjectDirectory(status="ready", projects=projects)
