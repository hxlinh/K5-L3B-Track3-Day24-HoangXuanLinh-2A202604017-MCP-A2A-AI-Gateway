"""Web app AG-UI: POST /agent (RunAgentInput -> SSE), GET / (giao diện 2 khung), GET /cases."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway

from .runner import AgentRunner

INDEX_HTML = Path(__file__).with_name("index.html")
AGUI_TRACE = Path("traces") / "agui-trace.jsonl"  # tách khỏi traces/trace.jsonl của bài nộp


def build_app(root: Path, runner: AgentRunner | None = None) -> Starlette:
    root = root.resolve()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        if runner is not None:  # test / nhúng: runner dựng sẵn
            app.state.runner = runner
            yield
            return
        settings = Settings.load(root)  # MCP_API_KEY chỉ ở phía server, không lên frontend
        contracts = Contracts(root / "contracts" / "schemas")
        case_set = load_case_set(root)
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as source:
            app.state.runner = AgentRunner(source=source, cases=case_set.cases,
                                           contracts=contracts, trace_path=root / AGUI_TRACE)
            yield

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(INDEX_HTML.read_text(encoding="utf-8"))

    async def cases(request: Request) -> JSONResponse:
        current: AgentRunner = request.app.state.runner
        return JSONResponse({"cases": [{"case_id": cid, "message": case.get("customer_message")}
                                       for cid, case in current.cases.items()]})

    async def agent(request: Request) -> Response:
        try:
            run_input = RunAgentInput.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"error": f"invalid RunAgentInput: {exc}"}, status_code=422)
        encoder = EventEncoder(accept=request.headers.get("accept"))
        current: AgentRunner = request.app.state.runner

        async def stream() -> AsyncIterator[str]:
            async for event in current.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", agent, methods=["POST"])], lifespan=lifespan)
