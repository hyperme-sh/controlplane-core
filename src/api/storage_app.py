"""Narrow Spanopticon tenant storage process; no monolith startup or seeding."""
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from controlplane_api.exceptions import ApiBaseException, NotFoundException, ConflictException, UnauthorizedException, InvalidOperationException
from controlplane_api.version import router as version_router
from api.infrastructure.security.storage_session import authenticated_tenant
from api.interfaces.api_controllers.tenant_objects_endpoint import router as objects
from api.interfaces.api_controllers.tenant_storage_admin_endpoint import router as administration
from api.interfaces.api_controllers.tenant_records_endpoint import router as records
from api.interfaces.api_controllers.tenant_replays_endpoint import router as replays
from api.interfaces.api_controllers.media_allocation_endpoint import router as allocations
from api.infrastructure.security.media_allocation_settings import load_issuers
from api.infrastructure.security.group_allocation_settings import load_issuers as load_group_issuers
from api.interfaces.api_controllers.group_payload_endpoint import router as group_payloads, group_payload_capacity
from api.interfaces.api_controllers.group_allocation_endpoint import router as group_allocations, group_allocation_capacity
from api.interfaces.api_controllers.media_retirement_endpoint import router as retirement
from api.interfaces.api_controllers.media_payload_endpoint import router as payloads
from api.interfaces.api_controllers.media_observation_endpoint import router as observations, observation_capacity


@asynccontextmanager
async def startup(app: FastAPI):
    app.state.media_allocation_issuers = load_issuers()
    app.state.group_allocation_issuers = load_group_issuers()
    yield


app = FastAPI(title='Spanopticon tenant storage', lifespan=startup, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(version_router)
app.include_router(objects, prefix='/api/v1')
app.include_router(administration, prefix='/api/v1')
app.include_router(records, prefix='/api/v1')
app.include_router(replays, prefix='/api/v1')
app.include_router(allocations, prefix='/api/v1', dependencies=[Depends(authenticated_tenant)])
app.include_router(group_allocations, prefix='/api/v1', dependencies=[Depends(group_allocation_capacity, scope='request'), Depends(authenticated_tenant)])
app.include_router(retirement, prefix='/api/v1', dependencies=[Depends(authenticated_tenant)])


@app.exception_handler(ApiBaseException)
async def storage_error(request: Request, error: ApiBaseException):
    status, detail = 400, 'Invalid storage request'
    for kind, code, message in [(NotFoundException, 404, 'Storage not found'), (ConflictException, 409, 'Storage conflict'),
                               (UnauthorizedException, 401, 'Storage authentication required'), (InvalidOperationException, 406, 'Invalid storage operation')]:
        if isinstance(error, kind):
            status, detail = code, message
            break
    return JSONResponse(status_code=status, content={'detail': detail})


@app.get('/health')
async def health():
    """Process liveness. Provider and Plane failures surface on their operations."""
    return {'status': 'ok'}

app.include_router(observations, prefix='/api/v1', dependencies=[Depends(observation_capacity, scope='request'), Depends(authenticated_tenant)])
app.include_router(payloads, prefix='/api/v1', dependencies=[Depends(authenticated_tenant)])

app.include_router(group_payloads, prefix="/api/v1", dependencies=[Depends(group_payload_capacity, scope="request"), Depends(authenticated_tenant)])
