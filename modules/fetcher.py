"""
GitHub Data Fetcher Module
Fetches commits, PRs, reviews, and other data from GitHub repositories
"""
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict

from utils.github_client import GitHubClient
from utils.pr_cache import PRCache

logger = logging.getLogger(__name__)


@dataclass
class PullRequestData:
    """Structured pull request data"""
    pr_number: int
    title: str
    state: str
    author: str
    author_type: str  # User or Bot
    created_at: datetime
    updated_at: datetime
    closed_at: Optional[datetime]
    merged_at: Optional[datetime]
    repository: str
    organization: str
    url: str
    
    # PR metrics
    additions: int
    deletions: int
    changed_files: int
    
    # Labels
    labels: List[str]
    size_label: Optional[str]  # e.g., "size/S", "size/M", "size/L"
    
    # Commits
    commits: List[Dict[str, Any]]
    commit_count: int
    
    # Reviews
    reviews: List[Dict[str, Any]]
    review_count: int
    
    # Comments
    review_comments: List[Dict[str, Any]]
    review_comment_count: int
    issue_comments: List[Dict[str, Any]]
    issue_comment_count: int
    
    # Additional metadata
    is_draft: bool
    is_merged: bool
    merge_commit_sha: Optional[str]
    base_ref: str
    head_ref: str
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization"""
        data = asdict(self)
        # Convert datetime objects to ISO strings
        for key, value in data.items():
            if isinstance(value, datetime):
                data[key] = value.isoformat()
        return data


class GitHubFetcher:
    """Fetches data from GitHub repositories"""
    
    def __init__(self, client: GitHubClient, max_workers: int = 10, use_cache: bool = True):
        self.client = client
        self.max_workers = max_workers
        self.use_cache = use_cache
        self.pr_cache = PRCache() if use_cache else None
    
    def parse_repo_reference(self, repo_ref: str) -> tuple[str, str]:
        """
        Parse repository reference into (owner, repo) tuple
        
        Args:
            repo_ref: Either "owner/repo" or just "repo"
        
        Returns:
            Tuple of (owner, repo)
        """
        if '/' in repo_ref:
            parts = repo_ref.split('/', 1)
            return parts[0], parts[1]
        return None, repo_ref
    
    def fetch_organization_repos(self, org: str) -> List[Dict[str, Any]]:
        """Fetch all repositories for an organization"""
        logger.info(f"Fetching repositories for organization: {org}")
        repos = self.client.get_org_repos(org)
        logger.info(f"Found {len(repos)} repositories")
        return repos
    
    def _extract_size_label(self, labels: List[Dict[str, Any]]) -> Optional[str]:
        """Extract size label from PR labels"""
        for label in labels:
            label_name = label.get('name', '')
            if label_name.startswith('size/'):
                return label_name
        return None
    
    def _fetch_pr_details(self, owner: str, repo: str, pr: Dict[str, Any]) -> Optional[PullRequestData]:
        """Fetch detailed information for a single PR"""
        pr_number = pr['number']
        
        # Check cache first
        if self.pr_cache:
            cached_data = self.pr_cache.load_pr_details(owner, repo, pr_number)
            if cached_data:
                logger.debug(f"♻️  Using cached PR #{pr_number} in {owner}/{repo}")
                return self._pr_dict_to_data(cached_data, owner, repo)
        
        try:
            logger.debug(f"Fetching details for PR #{pr_number} in {owner}/{repo}")
            
            # Fetch commits
            commits = []
            try:
                commits = self.client.get_pr_commits(owner, repo, pr_number)
            except Exception as e:
                logger.warning(f"Could not fetch commits for PR #{pr_number}: {e}")
            
            # Fetch reviews
            reviews = []
            try:
                reviews = self.client.get_pr_reviews(owner, repo, pr_number)
            except Exception as e:
                logger.warning(f"Could not fetch reviews for PR #{pr_number}: {e}")
            
            # Fetch review comments
            review_comments = []
            try:
                review_comments = self.client.get_pr_review_comments(owner, repo, pr_number)
            except Exception as e:
                logger.warning(f"Could not fetch review comments for PR #{pr_number}: {e}")
            
            # Fetch issue comments
            issue_comments = []
            try:
                issue_comments = self.client.get_issue_comments(owner, repo, pr_number)
            except Exception as e:
                logger.warning(f"Could not fetch issue comments for PR #{pr_number}: {e}")
            
            # Extract labels
            labels = [label['name'] for label in pr.get('labels', [])]
            size_label = self._extract_size_label(pr.get('labels', []))
            
            # Determine author type
            author = pr.get('user', {})
            author_name = author.get('login', 'unknown')
            author_type = author.get('type', 'User')
            
            # Parse dates
            created_at = datetime.fromisoformat(pr['created_at'].replace('Z', '+00:00'))
            updated_at = datetime.fromisoformat(pr['updated_at'].replace('Z', '+00:00'))
            
            closed_at = None
            if pr.get('closed_at'):
                closed_at = datetime.fromisoformat(pr['closed_at'].replace('Z', '+00:00'))
            
            merged_at = None
            if pr.get('merged_at'):
                merged_at = datetime.fromisoformat(pr['merged_at'].replace('Z', '+00:00'))
            
            pr_data = PullRequestData(
                pr_number=pr_number,
                title=pr.get('title', ''),
                state=pr.get('state', 'unknown'),
                author=author_name,
                author_type=author_type,
                created_at=created_at,
                updated_at=updated_at,
                closed_at=closed_at,
                merged_at=merged_at,
                repository=repo,
                organization=owner,
                url=pr.get('html_url', ''),
                additions=pr.get('additions', 0),
                deletions=pr.get('deletions', 0),
                changed_files=pr.get('changed_files', 0),
                labels=labels,
                size_label=size_label,
                commits=commits,
                commit_count=len(commits),
                reviews=reviews,
                review_count=len(reviews),
                review_comments=review_comments,
                review_comment_count=len(review_comments),
                issue_comments=issue_comments,
                issue_comment_count=len(issue_comments),
                is_draft=pr.get('draft', False),
                is_merged=pr.get('merged', False),
                merge_commit_sha=pr.get('merge_commit_sha'),
                base_ref=pr.get('base', {}).get('ref', ''),
                head_ref=pr.get('head', {}).get('ref', ''),
            )
            
            # Cache the PR details for future use
            if self.pr_cache:
                cache_data = pr_data.to_dict()
                self.pr_cache.save_pr_details(owner, repo, pr_number, cache_data)
            
            return pr_data
        
        except Exception as e:
            logger.error(f"Error fetching details for PR #{pr_number} in {owner}/{repo}: {e}")
            return None
    
    def _pr_dict_to_data(self, data: Dict, owner: str, repo: str) -> PullRequestData:
        """Convert cached dictionary back to PullRequestData"""
        # Convert ISO strings back to datetime objects
        for key in ['created_at', 'updated_at', 'closed_at', 'merged_at']:
            if data.get(key):
                data[key] = datetime.fromisoformat(data[key])
        
        return PullRequestData(**data)
    
    def fetch_repository_prs(self, owner: str, repo: str, 
                           since: Optional[datetime] = None,
                           until: Optional[datetime] = None,
                           parallel: bool = True,
                           skip_pr_numbers: Optional[set] = None,
                           checkpoint_callback: Optional[callable] = None,
                           batch_write_callback: Optional[callable] = None,
                           batch_size: int = 50,
                           filter_by_created: bool = False) -> List[PullRequestData]:
        """
        Fetch pull requests and their details for a repository
        
        Args:
            owner: Repository owner/organization
            repo: Repository name
            since: Only fetch PRs updated/created after this date
            until: Only fetch PRs updated/created before this date
            parallel: Whether to fetch PR details in parallel
            skip_pr_numbers: Set of PR numbers to skip (already processed)
            checkpoint_callback: Optional callback to save progress (pr_numbers_list)
            batch_write_callback: Optional callback to write batch of PRs (pr_data_list)
            batch_size: Number of PRs to collect before calling batch_write_callback
            filter_by_created: If True, filter by created_at instead of updated_at
        
        Returns:
            List of PullRequestData objects
        """
        date_field = "created_at" if filter_by_created else "updated_at"
        logger.info(f"Fetching PRs for {owner}/{repo} (filtering by {date_field})")
        
        # Try to load PR list from cache first
        # Include filter_by_created in cache key to avoid mismatches
        since_str = since.isoformat() if since else None
        until_str = until.isoformat() if until else None
        cache_key_suffix = f"_created" if filter_by_created else ""
        
        prs = None
        if self.pr_cache:
            prs = self.pr_cache.load_pr_list(owner, repo, since_str, until_str, 
                                            filter_by_created=filter_by_created)
        
        # If not in cache, fetch from GitHub
        if prs is None:
            logger.info(f"Fetching PR list from GitHub API...")
            prs = self.client.get_pull_requests(owner, repo, state="all", 
                                               since=since, until=until,
                                               filter_by_created=filter_by_created)
            logger.info(f"Found {len(prs)} PRs in {owner}/{repo}")
            
            # Cache the PR list
            if self.pr_cache:
                self.pr_cache.save_pr_list(owner, repo, prs, since_str, until_str,
                                          filter_by_created=filter_by_created)
        else:
            logger.info(f"Found {len(prs)} PRs in {owner}/{repo} (from cache)")
        
        if not prs:
            return []
        
        # Check which PRs are already cached
        cached_pr_numbers = set()
        if self.pr_cache:
            cached_pr_numbers = set(self.pr_cache.get_cached_pr_numbers(owner, repo))
            if cached_pr_numbers:
                logger.info(f"♻️  Found {len(cached_pr_numbers)} cached PRs for {owner}/{repo}")
        
        # Filter out already processed PRs if resuming (combine skip list and cache)
        all_skip_prs = (skip_pr_numbers or set()) | cached_pr_numbers
        
        if all_skip_prs:
            original_count = len(prs)
            prs_to_fetch = [pr for pr in prs if pr['number'] not in all_skip_prs]
            cached_prs = [pr for pr in prs if pr['number'] in cached_pr_numbers and pr['number'] not in (skip_pr_numbers or set())]
            
            skipped = original_count - len(prs_to_fetch) - len(cached_prs)
            logger.info(f"♻️  Cached: {len(cached_prs)} PRs, Skipping: {skipped} PRs, Fetching: {len(prs_to_fetch)} new PRs")
            prs = prs_to_fetch
        else:
            cached_prs = []
        
        if not prs and not cached_prs:
            logger.info(f"All PRs already processed for {owner}/{repo}")
            return []
        
        # Load cached PRs first
        pr_data_list = []
        if self.pr_cache and cached_prs:
            logger.info(f"📂 Loading {len(cached_prs)} PRs from local cache (skipping GitHub API)...")
            loaded_count = 0
            for pr in cached_prs:
                cached_data = self.pr_cache.load_pr_details(owner, repo, pr['number'])
                if cached_data:
                    pr_data_list.append(self._pr_dict_to_data(cached_data, owner, repo))
                    loaded_count += 1
            logger.info(f"✅ Loaded {loaded_count} PRs from cache (saved {loaded_count * 5} API calls!)")
        
        # Fetch detailed information for remaining PRs with incremental batching
        processed_pr_numbers = []
        checkpoint_batch_size = 10  # Save checkpoint every 10 PRs
        current_batch = []  # Batch for incremental writes
        
        if parallel and len(prs) > 1:
            # Parallel processing with incremental batching
            logger.debug(f"  🔄 Fetching PR details in parallel for {owner}/{repo} ({len(prs)} PRs)")
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                future_to_pr = {
                    executor.submit(self._fetch_pr_details, owner, repo, pr): pr
                    for pr in prs
                }
                
                for i, future in enumerate(as_completed(future_to_pr)):
                    pr = future_to_pr[future]
                    pr_data = future.result()
                    if pr_data:
                        pr_data_list.append(pr_data)
                        current_batch.append(pr_data)
                        processed_pr_numbers.append(pr['number'])
                        
                        # Write batch to BigQuery when batch_size is reached
                        if batch_write_callback and len(current_batch) >= batch_size:
                            logger.info(f"  💾 Writing batch of {len(current_batch)} PRs to BigQuery...")
                            batch_write_callback(current_batch)
                            current_batch = []  # Clear batch
                        
                        # Save checkpoint periodically
                        if checkpoint_callback and len(processed_pr_numbers) % checkpoint_batch_size == 0:
                            checkpoint_callback(processed_pr_numbers)
                            logger.debug(f"  💾 Checkpoint: {len(processed_pr_numbers)}/{len(prs)} PRs processed")
        else:
            # Sequential processing with incremental batching
            for i, pr in enumerate(prs):
                pr_data = self._fetch_pr_details(owner, repo, pr)
                if pr_data:
                    pr_data_list.append(pr_data)
                    current_batch.append(pr_data)
                    processed_pr_numbers.append(pr['number'])
                    
                    # Write batch to BigQuery when batch_size is reached
                    if batch_write_callback and len(current_batch) >= batch_size:
                        logger.info(f"  💾 Writing batch of {len(current_batch)} PRs to BigQuery...")
                        batch_write_callback(current_batch)
                        current_batch = []  # Clear batch
                    
                    # Save checkpoint periodically
                    if checkpoint_callback and len(processed_pr_numbers) % checkpoint_batch_size == 0:
                        checkpoint_callback(processed_pr_numbers)
                        logger.debug(f"  💾 Checkpoint: {len(processed_pr_numbers)}/{len(prs)} PRs processed")
        
        # Write any remaining PRs in the final batch
        if batch_write_callback and current_batch:
            logger.info(f"  💾 Writing final batch of {len(current_batch)} PRs to BigQuery...")
            batch_write_callback(current_batch)
        
        # Final checkpoint if there are remaining PRs
        if checkpoint_callback and processed_pr_numbers:
            checkpoint_callback(processed_pr_numbers)
        
        logger.info(f"Successfully fetched details for {len(pr_data_list)} PRs")
        return pr_data_list
    
    def fetch_organization_prs(self, org: str,
                              since: Optional[datetime] = None,
                              until: Optional[datetime] = None,
                              parallel: bool = True,
                              repo_filter: Optional[List[str]] = None,
                              filter_by_created: bool = False) -> Dict[str, List[PullRequestData]]:
        """
        Fetch pull requests for all repositories in an organization
        
        Args:
            org: Organization name (used as fallback if repo doesn't specify owner)
            since: Only fetch PRs updated/created after this date
            until: Only fetch PRs updated/created before this date
            parallel: Whether to fetch data in parallel
            repo_filter: Optional list of repository references to fetch (if None, fetch all)
                        Can be:
                        - Just repo name: "scio" (uses org parameter)
                        - Full reference: "askscio/scio", "gleanwork/mcp-server-internal"
            filter_by_created: If True, filter by created_at instead of updated_at
        
        Returns:
            Dictionary mapping repository full names (org/repo) to lists of PullRequestData
        """
        logger.info(f"Fetching PRs for organization: {org}")
        
        # Parse repo_filter to determine which repos to fetch
        repos_to_fetch = []
        
        if repo_filter:
            # Parse each repo reference
            for repo_ref in repo_filter:
                owner, repo = self.parse_repo_reference(repo_ref)
                if owner is None:
                    owner = org  # Use default org if not specified
                repos_to_fetch.append({'owner': owner, 'name': repo, 'full_name': f"{owner}/{repo}"})
            logger.info(f"Fetching {len(repos_to_fetch)} specified repositories")
        else:
            # Get all repositories for the organization
            repos = self.fetch_organization_repos(org)
            repos_to_fetch = [
                {'owner': org, 'name': r['name'], 'full_name': f"{org}/{r['name']}"} 
                for r in repos
            ]
        
        all_prs = {}
        
        if parallel and len(repos_to_fetch) > 1:
            # Parallel processing across repositories
            num_workers = min(self.max_workers, len(repos_to_fetch))
            logger.info(f"🚀 Starting parallel fetch with {num_workers} workers for {len(repos_to_fetch)} repositories")
            
            with ThreadPoolExecutor(max_workers=num_workers) as executor:
                future_to_repo = {
                    executor.submit(
                        self.fetch_repository_prs,
                        repo['owner'],
                        repo['name'],
                        since,
                        until,
                        parallel=True,  # Also parallelize within each repo
                        filter_by_created=filter_by_created
                    ): repo
                    for repo in repos_to_fetch
                }
                
                completed = 0
                for future in as_completed(future_to_repo):
                    repo = future_to_repo[future]
                    repo_full_name = repo['full_name']
                    completed += 1
                    try:
                        prs = future.result()
                        all_prs[repo_full_name] = prs
                        logger.info(f"✅ [{completed}/{len(repos_to_fetch)}] Fetched {len(prs)} PRs from {repo_full_name}")
                    except Exception as e:
                        logger.error(f"❌ [{completed}/{len(repos_to_fetch)}] Error fetching PRs from {repo_full_name}: {e}")
                        all_prs[repo_full_name] = []
        else:
            # Sequential processing
            for repo in repos_to_fetch:
                repo_full_name = repo['full_name']
                try:
                    prs = self.fetch_repository_prs(repo['owner'], repo['name'], since, until, 
                                                   parallel=False, filter_by_created=filter_by_created)
                    all_prs[repo_full_name] = prs
                    logger.info(f"Fetched {len(prs)} PRs from {repo_full_name}")
                except Exception as e:
                    logger.error(f"Error fetching PRs from {repo_full_name}: {e}")
                    all_prs[repo_full_name] = []
        
        total_prs = sum(len(prs) for prs in all_prs.values())
        logger.info(f"Fetched total of {total_prs} PRs from {len(all_prs)} repositories")
        
        return all_prs

