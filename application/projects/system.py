from functools import lru_cache

from eventsourcing.system import SingleThreadedRunner, System

from infrastructure.config import get_settings
from .service import Projects
from infrastructure.projections.projects import ProjectReadModel


@lru_cache
def get_runner() -> SingleThreadedRunner:
    system = System(pipes=[[Projects, ProjectReadModel]])
    runner = SingleThreadedRunner(system, env=get_settings().es_env())
    runner.start()
    return runner


def get_projects_app() -> Projects:
    return get_runner().get(Projects)
