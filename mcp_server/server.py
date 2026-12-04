
from mcp.server.mcpserver import MCPServer
from tools.place_search_tool import PlaceSearchTool

mcp = MCPServer("AI Trip Planner")

place_search = PlaceSearchTool()


@mcp.tool()
def search_attractions(place: str) -> str:
    """Search for tourist attractions in a given destination."""
    return place_search.place_search_tool_list[0].invoke(
        {"place": place}
    )

if __name__ == "__main__":
    mcp.run(transport="stdio")
