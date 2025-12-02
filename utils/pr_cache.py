"""
PR details cache - stores raw GitHub PR data to avoid re-fetching
Caches both PR lists and PR details
"""
import json
import logging
from pathlib import Path
from typing import Dict, Optional, List
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


class PRCache:
    """Local cache for PR details to avoid re-fetching from GitHub"""
    
    def __init__(self, cache_dir: str = ".pr_cache"):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
    
    def _get_cache_file(self, owner: str, repo: str, pr_number: int) -> Path:
        """Get cache file path for a PR"""
        repo_dir = self.cache_dir / owner / repo
        repo_dir.mkdir(parents=True, exist_ok=True)
        return repo_dir / f"pr_{pr_number}.json"
    
    def save_pr_details(self, owner: str, repo: str, pr_number: int, pr_data: Dict):
        """Save PR details to cache"""
        cache_file = self._get_cache_file(owner, repo, pr_number)
        try:
            with open(cache_file, 'w') as f:
                json.dump(pr_data, f)
            logger.debug(f"💾 Cached PR #{pr_number} for {owner}/{repo}")
        except Exception as e:
            logger.warning(f"Failed to cache PR #{pr_number}: {e}")
    
    def load_pr_details(self, owner: str, repo: str, pr_number: int) -> Optional[Dict]:
        """Load PR details from cache"""
        cache_file = self._get_cache_file(owner, repo, pr_number)
        
        if not cache_file.exists():
            return None
        
        try:
            with open(cache_file, 'r') as f:
                data = json.load(f)
            logger.debug(f"✅ Loaded PR #{pr_number} from cache")
            return data
        except Exception as e:
            logger.warning(f"Failed to load cached PR #{pr_number}: {e}")
            return None
    
    def has_pr(self, owner: str, repo: str, pr_number: int) -> bool:
        """Check if PR details are cached"""
        cache_file = self._get_cache_file(owner, repo, pr_number)
        return cache_file.exists()
    
    def get_cached_pr_numbers(self, owner: str, repo: str) -> List[int]:
        """Get list of cached PR numbers for a repository"""
        repo_dir = self.cache_dir / owner / repo
        
        if not repo_dir.exists():
            return []
        
        pr_numbers = []
        for cache_file in repo_dir.glob("pr_*.json"):
            try:
                pr_number = int(cache_file.stem.replace('pr_', ''))
                pr_numbers.append(pr_number)
            except:
                continue
        
        return sorted(pr_numbers)
    
    def clear_repo_cache(self, owner: str, repo: str):
        """Clear cache for a specific repository"""
        repo_dir = self.cache_dir / owner / repo
        
        if repo_dir.exists():
            import shutil
            shutil.rmtree(repo_dir)
            logger.info(f"🧹 Cleared cache for {owner}/{repo}")
    
    def save_pr_list(self, owner: str, repo: str, pr_list: List[Dict], 
                     since: Optional[str] = None, until: Optional[str] = None,
                     filter_by_created: bool = False):
        """
        Save the PR list to cache
        
        Args:
            owner: Repository owner
            repo: Repository name
            pr_list: List of PR objects from GitHub API
            since: Date filter used
            until: Date filter used
            filter_by_created: Whether filtering was done by created_at vs updated_at
        """
        repo_dir = self.cache_dir / owner / repo
        repo_dir.mkdir(parents=True, exist_ok=True)
        
        # Use different cache file for created vs updated filtering
        cache_file = repo_dir / f"_pr_list{'_created' if filter_by_created else ''}.json"
        
        cache_data = {
            "cached_at": datetime.now().isoformat(),
            "since": since,
            "until": until,
            "filter_by_created": filter_by_created,
            "pr_count": len(pr_list),
            "pr_list": pr_list
        }
        
        try:
            with open(cache_file, 'w') as f:
                json.dump(cache_data, f)
            logger.info(f"💾 Cached PR list for {owner}/{repo}: {len(pr_list)} PRs")
        except Exception as e:
            logger.warning(f"Failed to cache PR list: {e}")
    
    def load_pr_list(self, owner: str, repo: str, 
                     since: Optional[str] = None, until: Optional[str] = None,
                     max_age_hours: int = 24,
                     filter_by_created: bool = False) -> Optional[List[Dict]]:
        """
        Load PR list from cache if available and recent
        
        Args:
            owner: Repository owner
            repo: Repository name
            since: Date filter to match
            until: Date filter to match
            max_age_hours: Maximum age of cache in hours (default: 24)
            filter_by_created: Whether filtering was done by created_at vs updated_at
        
        Returns:
            List of PR objects if cache valid, None otherwise
        """
        # Use different cache file for created vs updated filtering
        cache_file = self.cache_dir / owner / repo / f"_pr_list{'_created' if filter_by_created else ''}.json"
        
        if not cache_file.exists():
            return None
        
        try:
            with open(cache_file, 'r') as f:
                cache_data = json.load(f)
            
            # Check if cache matches the query parameters (including filter_by_created)
            if (cache_data.get('since') != since or 
                cache_data.get('until') != until or
                cache_data.get('filter_by_created', False) != filter_by_created):
                logger.debug(f"PR list cache exists but filters don't match")
                return None
            
            # Check cache age
            cached_at = datetime.fromisoformat(cache_data['cached_at'])
            age = datetime.now() - cached_at
            
            if age > timedelta(hours=max_age_hours):
                logger.debug(f"PR list cache expired (age: {age.total_seconds()/3600:.1f}h)")
                return None
            
            pr_list = cache_data.get('pr_list', [])
            logger.info(f"♻️  Using cached PR list for {owner}/{repo}: {len(pr_list)} PRs (age: {age.total_seconds()/60:.0f}m)")
            logger.info(f"   💰 Saved ~{len(pr_list)//100 + 1} API calls!")
            
            return pr_list
            
        except Exception as e:
            logger.warning(f"Failed to load PR list cache: {e}")
            return None
    
    def load_all_cached_prs(self, owner: str, repo: str) -> List[Dict]:
        """
        Load all cached PR details for a repository
        
        Args:
            owner: Repository owner
            repo: Repository name
        
        Returns:
            List of PR detail dictionaries
        """
        repo_dir = self.cache_dir / owner / repo
        
        if not repo_dir.exists():
            return []
        
        cached_prs = []
        for cache_file in repo_dir.glob("pr_*.json"):
            try:
                pr_number = int(cache_file.stem.replace('pr_', ''))
                pr_data = self.load_pr_details(owner, repo, pr_number)
                if pr_data:
                    cached_prs.append(pr_data)
            except Exception as e:
                logger.warning(f"Failed to load cached PR from {cache_file}: {e}")
                continue
        
        logger.info(f"📂 Loaded {len(cached_prs)} cached PRs for {owner}/{repo}")
        return cached_prs

