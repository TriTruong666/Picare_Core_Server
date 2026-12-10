from fastapi import APIRouter

from app.api.v1 import bots, chat, evals, knowledge, memory, models_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(bots.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(evals.router)
api_v1_router.include_router(knowledge.router)
api_v1_router.include_router(memory.router)
api_v1_router.include_router(models_router.router)
