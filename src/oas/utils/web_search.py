#!/usr/bin/env python3
"""
OAS Web Search Utility - LibGuide queries and general search
"""

import asyncio
import json
import os
from typing import Dict, Any, List, Optional
from urllib.parse import quote_plus

import httpx


async def search_web(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """
    Search the web using available search APIs.
    Falls back to multiple providers.
    """
    # Try SerpAPI first if available
    serpapi_key = os.getenv("SERPAPI_KEY")
    if serpapi_key:
        return await search_serpapi(query, limit, serpapi_key)
    
    # Try Bing if available
    bing_key = os.getenv("BING_API_KEY")
    if bing_key:
        return await search_bing(query, limit, bing_key)
    
    # Try DuckDuckGo HTML scraping (no API key needed)
    return await search_duckduckgo(query, limit)


async def search_serpapi(query: str, limit: int, api_key: str) -> List[Dict[str, Any]]:
    """Search via SerpAPI."""
    url = "https://serpapi.com/search.json"
    params = {
        "q": query,
        "api_key": api_key,
        "num": min(limit, 100),
        "engine": "google",
    }
    
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
    
    results = []
    for item in data.get("organic_results", [])[:limit]:
        results.append({
            "title": item.get("title"),
            "url": item.get("link"),
            "snippet": item.get("snippet"),
            "position": item.get("position"),
        })
    
    return results


async def search_bing(query: str, limit: int, api_key: str) -> List[Dict[str, Any]]:
    """Search via Bing Web Search API."""
    url = "https://api.bing.microsoft.com/v7.0/search"
    headers = {"Ocp-Apim-Subscription-Key": api_key}
    params = {"q": query, "count": min(limit, 50), "responseFilter": "Webpages"}
    
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(url, headers=headers, params=params)
        resp.raise_for_status()
        data = resp.json()
    
    results = []
    for item in data.get("webPages", {}).get("value", [])[:limit]:
        results.append({
            "title": item.get("name"),
            "url": item.get("url"),
            "snippet": item.get("snippet"),
        })
    
    return results


async def search_duckduckgo(query: str, limit: int) -> List[Dict[str, Any]]:
    """Search via DuckDuckGo HTML (no API key, but less reliable)."""
    url = "https://html.duckduckgo.com/html/"
    params = {"q": query}
    headers = {"User-Agent": "Mozilla/5.0 (compatible; OAS/1.0)"}
    
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(url, data=params, headers=headers)
        resp.raise_for_status()
        html = resp.text
    
    # Parse HTML for results
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    
    results = []
    for result in soup.select(".result__snippet")[:limit]:
        link = result.find_previous("a", class_="result__snippet")
        if not link:
            link = result.find_previous("a", class_="result__url")
        
        title_elem = result.find_previous("a", class_="result__snippet")
        title = title_elem.get_text(strip=True) if title_elem else ""
        
        url_elem = result.find_previous("a", class_="result__url")
        url = url_elem.get("href") if url_elem else ""
        
        snippet = result.get_text(strip=True)
        
        if url:
            results.append({
                "title": title,
                "url": url,
                "snippet": snippet,
            })
    
    return results


async def extract_links_from_page(url: str) -> List[Dict[str, str]]:
    """Extract all outbound links from a page."""
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        try:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; OAS/1.0)"})
            resp.raise_for_status()
            html = resp.text
        except Exception:
            return []
    
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith(("http://", "https://")):
            links.append({
                "url": href,
                "anchor_text": a.get_text(strip=True)[:200],
                "title": a.get("title", ""),
            })
    
    return links


async def check_url_status(url: str, timeout: int = 10) -> Dict[str, Any]:
    """Check HTTP status of a URL."""
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        try:
            resp = await client.head(url)
            return {
                "url": url,
                "status_code": resp.status_code,
                "is_broken": resp.status_code >= 400,
                "final_url": str(resp.url),
                "content_type": resp.headers.get("content-type"),
            }
        except httpx.TimeoutException:
            return {"url": url, "status_code": 0, "is_broken": True, "error": "Timeout"}
        except httpx.TooManyRedirects:
            return {"url": url, "status_code": 0, "is_broken": True, "error": "Too many redirects"}
        except Exception as e:
            return {"url": url, "status_code": 0, "is_broken": True, "error": str(e)}


async def check_multiple_urls(urls: List[str], concurrency: int = 10) -> List[Dict[str, Any]]:
    """Check multiple URLs concurrently."""
    semaphore = asyncio.Semaphore(concurrency)
    
    async def check_one(url: str):
        async with semaphore:
            return await check_url_status(url)
    
    tasks = [check_one(url) for url in urls]
    return await asyncio.gather(*tasks)