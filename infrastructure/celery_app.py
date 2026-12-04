from celery import Celery

from infrastructure.config import get_settings

_settings = get_settings()
app = Celery("drexapi", broker=_settings.celery_broker_url, backend=_settings.celery_result_backend)
app.conf.update(task_serializer="json", accept_content=["json"], timezone="UTC")


@app.task(name="carousels.render")
def render_carousel(carousel_id: str) -> None:
	from uuid import UUID

	from infrastructure.carousels.adapters import default_renderer
	from application.carousels.pipeline import run_render
	from application.carousels.system import get_carousels_app

	run_render(get_carousels_app(), UUID(carousel_id), default_renderer())
