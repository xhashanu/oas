#!/usr/bin/env python3
"""
OAS Skill Wrapper - toolbox24-outreach-engine
"""

import json
import subprocess
import asyncio
from pathlib import Path
from typing import Dict, Any, List, Optional

from oas.config import settings
from oas.db import execute_raw, execute_scalar
from oas.utils.web_search import search_web, extract_links_from_page, check_multiple_urls


class OutreachEngineSkill:
    """Wrapper for toolbox24-outreach-engine skill operations."""
    
    def __init__(self, ops_dir: Path):
        self.ops_dir = ops_dir
        self.script_path = ops_dir / "scripts" / "libguide_pipeline.py"
        self.drafts_dir = ops_dir / "drafts"
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
    
    async def run_pipeline(self, queries_to_process: int = 2, max_drafts: int = 10) -> Dict[str, Any]:
        """Execute the libguide broken-link discovery pipeline."""
        
        # Get active queries from queue
        queries = await self._get_queries(queries_to_process)
        if not queries:
            return {"queries_processed": 0, "prospects_found": 0, "prospects_new": 0, "drafts_created": 0}
        
        all_prospects = []
        all_drafts = []
        
        for query_obj in queries:
            query = query_obj["query"]
            query_id = query_obj["id"]
            
            # Search for .edu resource pages
            search_results = await search_web(query, limit=20)
            
            # Filter for .edu domains
            edu_results = [r for r in search_results if ".edu" in r.get("url", "")]
            
            for result in edu_results[:10]:  # Limit per query
                url = result["url"]
                
                # Extract outbound links
                links = await extract_links_from_page(url)
                
                # Filter for converter/calculator links
                converter_links = [
                    l for l in links 
                    if any(kw in l["anchor_text"].lower() for kw in 
                          ["converter", "calculator", "conversion", "unit", "convert"])
                ]
                
                # Check link status
                if converter_links:
                    link_urls = [l["url"] for l in converter_links]
                    status_results = await check_multiple_urls(link_urls)
                    
                    for link, status in zip(converter_links, status_results):
                        if status.get("is_broken"):
                            # Found broken link - create prospect
                            prospect = await self._create_prospect_from_broken_link(
                                query_id=query_id,
                                source_url=url,
                                broken_link=link,
                                target_url=await self._find_toolbox_replacement(link["anchor_text"]),
                            )
                            if prospect:
                                all_prospects.append(prospect)
        
        # Create drafts for new prospects (up to max_drafts)
        new_prospects = [p for p in all_prospects if p.get("is_new")]
        drafts_created = 0
        
        for prospect in new_prospects[:max_drafts]:
            draft_result = await self._create_draft_for_prospect(prospect["id"])
            if draft_result:
                all_drafts.append(draft_result)
                drafts_created += 1
        
        # Save drafts to JSON file
        draft_file = self.drafts_dir / f"outreach-{__import__('datetime').datetime.now().strftime('%Y-%m-%d')}.json"
        with open(draft_file, "w") as f:
            json.dump(all_drafts, f, indent=2, default=str)
        
        # Update query last_run_at
        for query_obj in queries:
            await execute_raw(
                "UPDATE query_queue SET last_run_at = CURRENT_TIMESTAMP, run_count = run_count + 1 WHERE id = :id",
                {"id": query_obj["id"]}
            )
        
        return {
            "queries_processed": len(queries),
            "prospects_found": len(all_prospects),
            "prospects_new": len(new_prospects),
            "drafts_created": drafts_created,
            "draft_ids": [d["draft_id"] for d in all_drafts],
            "saved_to": str(draft_file),
        }
    
    async def _get_queries(self, limit: int) -> List[Dict[str, Any]]:
        """Get oldest queries from queue."""
        rows = await execute_raw("""
            SELECT * FROM query_queue 
            WHERE active = 1 
            ORDER BY last_run_at ASC NULLS FIRST, priority DESC
            LIMIT :limit
        """, {"limit": limit})
        return [dict(r) for r in rows]
    
    async def _create_prospect_from_broken_link(
        self, 
        query_id: int, 
        source_url: str, 
        broken_link: Dict[str, str],
        target_url: str,
    ) -> Optional[Dict[str, Any]]:
        """Create prospect from broken link discovery."""
        from urllib.parse import urlparse
        domain = urlparse(source_url).netloc
        
        # Check if already exists
        existing = await execute_raw("""
            SELECT id FROM prospects 
            WHERE domain = :domain AND broken_url = :broken_url
        """, {"domain": domain, "broken_url": broken_link["url"]})
        
        if existing:
            return {"id": existing[0]["id"], "is_new": False}
        
        # Insert new prospect
        await execute_raw("""
            INSERT INTO prospects (domain, contact_email, contact_name, source, source_url,
                                  broken_url, target_toolbox_url, anchor_text, page_section, priority)
            VALUES (:domain, :contact_email, :contact_name, 'libguide', :source_url,
                    :broken_url, :target_url, :anchor_text, :page_section, 50)
        """, {
            "domain": domain,
            "contact_email": f"librarian@{domain}",  # Placeholder - would need real contact discovery
            "contact_name": None,
            "source_url": source_url,
            "broken_url": broken_link["url"],
            "target_url": target_url,
            "anchor_text": broken_link["anchor_text"],
            "page_section": "Resource page",
        })
        
        prospect_id = await execute_scalar("SELECT last_insert_rowid()")
        return {"id": prospect_id, "is_new": True}
    
    async def _find_toolbox_replacement(self, anchor_text: str) -> str:
        """Find matching toolbox24.org page for anchor text."""
        # Simple keyword matching - in production would use search index
        keywords = anchor_text.lower()
        
        # Map common terms to toolbox24 URLs
        if "torque" in keywords:
            return "https://toolbox24.org/torque-converter"
        elif "pressure" in keywords:
            return "https://toolbox24.org/pressure-converter"
        elif "temperature" in keywords:
            return "https://toolbox24.org/temperature-converter"
        elif "length" in keywords or "distance" in keywords:
            return "https://toolbox24.org/length-converter"
        elif "weight" in keywords or "mass" in keywords:
            return "https://toolbox24.org/weight-converter"
        elif "volume" in keywords:
            return "https://toolbox24.org/volume-converter"
        elif "energy" in keywords:
            return "https://toolbox24.org/energy-converter"
        elif "power" in keywords:
            return "https://toolbox24.org/power-converter"
        elif "force" in keywords:
            return "https://toolbox24.org/force-converter"
        elif "angle" in keywords:
            return "https://toolbox24.org/angle-converter"
        elif "time" in keywords:
            return "https://toolbox24.org/time-converter"
        elif "speed" in keywords or "velocity" in keywords:
            return "https://toolbox24.org/speed-converter"
        elif "area" in keywords:
            return "https://toolbox24.org/area-converter"
        elif "density" in keywords:
            return "https://toolbox24.org/density-converter"
        else:
            return "https://toolbox24.org/converter"
    
    async def _create_draft_for_prospect(self, prospect_id: int) -> Optional[Dict[str, Any]]:
        """Create initial draft for a prospect."""
        from oas.mcp_server import call_tool
        
        result = await call_tool("draft_create", {
            "prospect_id": prospect_id,
            "step_number": 1,
        })
        
        import json
        return json.loads(result.content[0].text) if result.content else None