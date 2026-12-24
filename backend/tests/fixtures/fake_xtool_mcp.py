"""A stand-in for xtool-studio-mcp: same tool names, no xTool Studio needed."""

from mcp.server.fastmcp import FastMCP

server = FastMCP("fake-xtool")


@server.tool()
def list_machines() -> str:
    """List machines in the catalog."""
    return "xTool M2"


@server.tool()
def studio_convert_svg_file(svgPath: str, projectPath: str, machine: str) -> str:
    """Convert a local SVG file to XCS."""
    with open(svgPath, encoding="utf-8") as f:
        svg = f.read()
    return f"{machine}: {projectPath} from {len(svg)} bytes, text={'<text' in svg}"


@server.tool()
def studio_close_all_projects(onUnsaved: str = "prompt") -> str:
    """Close every Studio tab (must not reach the agent)."""
    return "closed"


if __name__ == "__main__":
    server.run()
