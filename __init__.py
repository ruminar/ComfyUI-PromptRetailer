from .nodes import PromptRetailerEngine, PromptRetailerSelector

NODE_CLASS_MAPPINGS = {
    "PromptRetailerEngine": PromptRetailerEngine,
    "PromptRetailerSelector": PromptRetailerSelector,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "PromptRetailerEngine": "PromptRetailer Engine",
    "PromptRetailerSelector": "PromptRetailer Selector",
}

WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
