import sys,json
from pathlib import Path
sys.path.insert(0,"/workspace/scratch/2729fa2f4ef3/meshquery_audit/Blender-AI-Bridge/addon")
import bpy
from blender_ai_bridge.tools import list_tools
from blender_ai_bridge.mcp_server import PROXY_TOOLS
a=list_tools();b=PROXY_TOOLS
d={"blender":bpy.app.version_string,"addon_count":len(a),"proxy_count":len(b),"all_names":sorted({x["name"] for x in a+b}),"schema_json_characters":len(json.dumps(a+b))}
Path("/workspace/scratch/2729fa2f4ef3/meshquery_audit/registry_inventory.json").write_text(json.dumps(d,indent=2))
print(json.dumps(d))
