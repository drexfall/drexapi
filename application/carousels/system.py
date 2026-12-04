from functools import lru_cache

from eventsourcing.system import SingleThreadedRunner, System

from infrastructure.config import get_settings

from .service import Carousels
from infrastructure.projections.carousels import CarouselReadModel


@lru_cache
def get_runner() -> SingleThreadedRunner:
	system = System(pipes=[[Carousels, CarouselReadModel]])
	runner = SingleThreadedRunner(system, env=get_settings().es_env())
	runner.start()
	return runner


def get_carousels_app() -> Carousels:
	return get_runner().get(Carousels)
