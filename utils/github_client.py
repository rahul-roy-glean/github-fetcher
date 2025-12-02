"""
GitHub API Client with rate limiting support
"""
import time
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime, timezone
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)


class RateLimiter:
    """Handles GitHub API rate limiting"""
    
    def __init__(self, max_requests_per_hour: int = 4500):
        self.max_requests_per_hour = max_requests_per_hour
        self.requests_made = 0
        self.window_start = time.time()
        self.remaining = None
        self.reset_time = None
        self.last_log_time = 0
        self.log_interval = 30  # Log rate limit status every 30 seconds
    
    def wait_if_needed(self):
        """Wait if we're approaching rate limits"""
        current_time = time.time()
        
        # Reset counter if we're in a new hour
        if current_time - self.window_start >= 3600:
            self.requests_made = 0
            self.window_start = current_time
        
        # Check if we need to wait based on GitHub's rate limit info
        if self.remaining is not None and self.remaining < 100:
            if self.reset_time and self.reset_time > current_time:
                wait_time = self.reset_time - current_time + 1
                logger.warning(f"Rate limit low ({self.remaining} remaining). Waiting {wait_time:.0f}s")
                time.sleep(wait_time)
                self.requests_made = 0
                return
        
        # Check if we're making too many requests per hour
        if self.requests_made >= self.max_requests_per_hour:
            elapsed = current_time - self.window_start
            if elapsed < 3600:
                wait_time = 3600 - elapsed
                logger.warning(f"Local rate limit reached. Waiting {wait_time:.0f}s")
                time.sleep(wait_time)
                self.requests_made = 0
                self.window_start = time.time()
    
    def update_from_headers(self, headers: Dict[str, str]):
        """Update rate limit info from response headers"""
        try:
            self.remaining = int(headers.get('X-RateLimit-Remaining', 5000))
            self.reset_time = int(headers.get('X-RateLimit-Reset', 0))
            
            # Periodically log rate limit status
            current_time = time.time()
            if current_time - self.last_log_time >= self.log_interval:
                if self.reset_time:
                    time_until_reset = max(0, self.reset_time - current_time)
                    minutes_until_reset = int(time_until_reset / 60)
                    logger.info(
                        f"⏱️  Rate Limit Status: {self.remaining} requests remaining "
                        f"(resets in {minutes_until_reset}m)"
                    )
                else:
                    logger.info(f"⏱️  Rate Limit Status: {self.remaining} requests remaining")
                self.last_log_time = current_time
        except (ValueError, TypeError):
            pass
        
        self.requests_made += 1


class GitHubClient:
    """GitHub API client with rate limiting and retry logic"""
    
    def __init__(self, token: str, max_requests_per_hour: int = 4500):
        self.token = token
        self.base_url = "https://api.github.com"
        self.rate_limiter = RateLimiter(max_requests_per_hour)
        
        # Setup session with retry logic and larger connection pool
        self.session = requests.Session()
        retry_strategy = Retry(
            total=5,
            backoff_factor=2,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"]
        )
        # Increase connection pool size for parallel operations
        adapter = HTTPAdapter(
            max_retries=retry_strategy,
            pool_connections=50,  # Number of connection pools to cache
            pool_maxsize=50       # Max number of connections in each pool
        )
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        
        self.session.headers.update({
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github.v3+json",
        })
    
    def _make_request(self, method: str, endpoint: str, **kwargs) -> requests.Response:
        """Make a request with rate limiting"""
        self.rate_limiter.wait_if_needed()
        
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        response = self.session.request(method, url, **kwargs)
        
        # Update rate limiter with response headers
        self.rate_limiter.update_from_headers(response.headers)
        
        response.raise_for_status()
        return response
    
    def get(self, endpoint: str, **kwargs) -> Dict[str, Any]:
        """Make a GET request"""
        response = self._make_request("GET", endpoint, **kwargs)
        return response.json()
    
    def get_paginated(self, endpoint: str, params: Optional[Dict] = None, 
                     max_pages: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get all pages of a paginated endpoint"""
        if params is None:
            params = {}
        
        params.setdefault('per_page', 100)
        
        results = []
        page = 1
        
        while True:
            if max_pages and page > max_pages:
                break
            
            params['page'] = page
            response = self._make_request("GET", endpoint, params=params)
            data = response.json()
            
            if not data:
                break
            
            results.extend(data if isinstance(data, list) else [data])
            
            # Check if there's a next page
            if 'Link' not in response.headers:
                break
            
            links = response.headers['Link']
            if 'rel="next"' not in links:
                break
            
            page += 1
            logger.debug(f"Fetching page {page} of {endpoint}")
        
        return results
    
    def get_org_repos(self, org: str) -> List[Dict[str, Any]]:
        """Get all repositories for an organization"""
        logger.info(f"Fetching repositories for organization: {org}")
        return self.get_paginated(f"/orgs/{org}/repos", params={"type": "all"})
    
    def _fetch_page(self, endpoint: str, page: int, params: Dict) -> tuple[List[Dict], bool]:
        """Fetch a single page and return (data, has_next)"""
        params['page'] = page
        response = self._make_request("GET", endpoint, params=params)
        prs = response.json()
        has_next = 'Link' in response.headers and 'rel="next"' in response.headers['Link']
        return prs, has_next
    
    def _find_start_page_binary(self, endpoint: str, params: Dict, until: datetime, 
                                filter_by_created: bool = False) -> int:
        """
        Use binary search to find the first page with PRs <= until date
        Returns the page number where PRs start being <= until
        
        Args:
            endpoint: API endpoint
            params: Request parameters
            until: Date threshold
            filter_by_created: If True, compare using created_at instead of updated_at
        """
        # Quick check: is page 1 already in range?
        prs, has_next = self._fetch_page(endpoint, page=1, params=params)
        if not prs:
            return 1
        
        # Use created_at or updated_at based on filter_by_created
        if filter_by_created:
            newest_pr_date = datetime.fromisoformat(prs[0]['created_at'].replace('Z', '+00:00'))
        else:
            newest_pr_date = datetime.fromisoformat(prs[0]['updated_at'].replace('Z', '+00:00'))
        
        if newest_pr_date <= until:
            logger.debug(f"Page 1 already in range (newest PR: {newest_pr_date.date()})")
            return 1
        
        # Phase 1: Exponential search to find upper bound (where PRs are in range)
        low = 1
        high = 2
        
        logger.debug(f"🔍 Finding upper bound with exponential search...")
        while high <= 1000:  # Reasonable cap
            prs, has_next = self._fetch_page(endpoint, high, params)
            
            if not prs or not has_next:
                # Reached end of pages
                break
            
            # Use created_at or updated_at based on filter_by_created
            if filter_by_created:
                newest_pr_date = datetime.fromisoformat(prs[0]['created_at'].replace('Z', '+00:00'))
            else:
                newest_pr_date = datetime.fromisoformat(prs[0]['updated_at'].replace('Z', '+00:00'))
            
            if newest_pr_date <= until:
                # Found upper bound - PRs at this page are in range
                break
            
            # Double the search space: 2, 4, 8, 16, 32, 64, 128, 256, 512
            low = high
            high = high * 2
        
        logger.debug(f"🔍 Bounds found: low={low} (too new), high={high} (in range)")
        
        # Phase 2: Binary search between low and high to find exact start page
        logger.debug(f"🔍 Binary search between pages {low} and {high}...")
        
        while low < high:
            mid = (low + high) // 2
            
            prs, has_next = self._fetch_page(endpoint, mid, params)
            
            if not prs:
                high = mid - 1
                continue
            
            # Use created_at or updated_at based on filter_by_created
            if filter_by_created:
                newest_pr_date = datetime.fromisoformat(prs[0]['created_at'].replace('Z', '+00:00'))
            else:
                newest_pr_date = datetime.fromisoformat(prs[0]['updated_at'].replace('Z', '+00:00'))
            
            if newest_pr_date > until:
                # PRs at mid are still too new, search higher pages
                low = mid + 1
            else:
                # PRs at mid are in range, but maybe we can find an earlier page
                high = mid
        
        result_page = low
        logger.debug(f"🎯 Binary search complete: Starting from page {result_page}")
        
        return result_page
    
    def get_pull_requests(self, owner: str, repo: str, 
                         state: str = "all",
                         since: Optional[datetime] = None,
                         until: Optional[datetime] = None,
                         filter_by_created: bool = False) -> List[Dict[str, Any]]:
        """
        Get pull requests for a repository with optimized date filtering
        
        Args:
            owner: Repository owner
            repo: Repository name
            state: PR state filter (all, open, closed)
            since: Only fetch PRs after this date
            until: Only fetch PRs before this date
            filter_by_created: If True, filter by created_at instead of updated_at
        
        Returns:
            List of PR dictionaries
        """
        logger.info(f"Fetching PRs for {owner}/{repo} (state={state}, filter_by={'created_at' if filter_by_created else 'updated_at'})")
        
        params = {
            "state": state,
            "sort": "created" if filter_by_created else "updated",
            "direction": "desc",
            "per_page": 100
        }
        
        filtered_prs = []
        
        # If we have date filters, use smart pagination
        if since or until:
            # Find start page if we have an until date (skip pages with only new PRs)
            start_page = 1
            if until:
                start_page = self._find_start_page_binary(
                    f"/repos/{owner}/{repo}/pulls", 
                    params.copy(), 
                    until,
                    filter_by_created=filter_by_created
                )
                if start_page > 1:
                    date_field = "created" if filter_by_created else "updated"
                    logger.info(f"📍 Binary search: Starting from page {start_page} (skipped ~{(start_page-1)*100} PRs > {until.date()})")
            
            page = start_page
            total_fetched = 0
            pages_fetched = 0
            
            while True:
                prs, has_next = self._fetch_page(f"/repos/{owner}/{repo}/pulls", page, params)
                
                if not prs:
                    break
                
                total_fetched += len(prs)
                pages_fetched += 1
                stop_pagination = False
                
                for pr in prs:
                    # Use created_at or updated_at based on filter_by_created
                    if filter_by_created:
                        pr_date = datetime.fromisoformat(pr['created_at'].replace('Z', '+00:00'))
                    else:
                        pr_date = datetime.fromisoformat(pr['updated_at'].replace('Z', '+00:00'))
                    
                    # Skip if too new (shouldn't happen if exponential search worked)
                    if until and pr_date > until:
                        continue
                    
                    # Stop if too old (before since)
                    if since and pr_date < since:
                        stop_pagination = True
                        break
                    
                    filtered_prs.append(pr)
                
                # Early stop if reached old PRs
                if stop_pagination:
                    date_field = "created" if filter_by_created else "updated"
                    logger.info(f"⏸️  Stopped at page {page}: Reached PRs older than {since.date()} (by {date_field}_at)")
                    break
                
                if not has_next:
                    break
                
                page += 1
                if pages_fetched % 10 == 0:
                    logger.debug(f"Fetched {pages_fetched} pages, {len(filtered_prs)} PRs in range so far...")
            
            logger.info(f"✅ Fetched {pages_fetched} pages ({total_fetched} PRs): {len(filtered_prs)} in date range")
        else:
            # No date filter, fetch all
            filtered_prs = self.get_paginated(f"/repos/{owner}/{repo}/pulls", params=params)
        
        return filtered_prs
    
    def get_pr_commits(self, owner: str, repo: str, pr_number: int) -> List[Dict[str, Any]]:
        """Get commits for a pull request"""
        return self.get_paginated(f"/repos/{owner}/{repo}/pulls/{pr_number}/commits")
    
    def get_pr_reviews(self, owner: str, repo: str, pr_number: int) -> List[Dict[str, Any]]:
        """Get reviews for a pull request"""
        return self.get_paginated(f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews")
    
    def get_pr_review_comments(self, owner: str, repo: str, pr_number: int) -> List[Dict[str, Any]]:
        """Get review comments for a pull request"""
        return self.get_paginated(f"/repos/{owner}/{repo}/pulls/{pr_number}/comments")
    
    def get_issue_comments(self, owner: str, repo: str, issue_number: int) -> List[Dict[str, Any]]:
        """Get issue comments (includes PR comments)"""
        return self.get_paginated(f"/repos/{owner}/{repo}/issues/{issue_number}/comments")
    
    def get_commit_details(self, owner: str, repo: str, sha: str) -> Dict[str, Any]:
        """Get detailed information about a commit"""
        return self.get(f"/repos/{owner}/{repo}/commits/{sha}")
    
    def get_rate_limit_status(self) -> Dict[str, Any]:
        """Get current rate limit status"""
        return self.get("/rate_limit")

