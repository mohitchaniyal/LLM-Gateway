from fastapi import APIRouter, Depends, HTTPException

config_router = APIRouter(
    prefix="/config",
    tags=["config"],
    responses={404: {"description": "Not found"}},
)

@config_router.get("/models")
async def get_models():
    """
    Get a list of available LLM models.
    """
    # Placeholder for actual model retrieval logic
    models = ["gpt-3", "gpt-4", "bert"]
    return {"models": models}