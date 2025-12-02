"""
Collector Job Module
Ongoing collection job that curates GitHub data and publishes to BigQuery
"""
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone, timedelta
from pathlib import Path
from google.cloud import bigquery
from google.cloud.exceptions import NotFound

from config import Config
from utils.github_client import GitHubClient
from utils.storage import GCSStorage
from utils.checkpoint import CheckpointManager
from modules.fetcher import GitHubFetcher, PullRequestData
from modules.schema import BigQuerySchema

logger = logging.getLogger(__name__)


class GitHubCollector:
    """Collects GitHub data and publishes to BigQuery (optionally via GCS)"""
    
    def __init__(self, config: Config):
        self.config = config
        self.github_client = GitHubClient(
            config.github_token,
            config.max_requests_per_hour
        )
        self.fetcher = GitHubFetcher(self.github_client, config.max_workers)
        self.bq_schema = BigQuerySchema(
            config.bigquery_project_id,
            config.bigquery_dataset_id,
            config.bigquery_location
        )
        self.bq_client = bigquery.Client(project=config.bigquery_project_id)
        
        # Initialize checkpoint manager (local files)
        self.checkpoint_mgr = CheckpointManager()
        
        # Initialize GCS storage if persistence is enabled (but not for dry runs)
        if config.persist_to_gcs and not config.dry_run:
            self.storage = GCSStorage(
                config.gcs_bucket_name,
                config.bigquery_project_id
            )
        else:
            self.storage = None
    
    def initialize_bigquery(self):
        """Initialize BigQuery dataset and tables"""
        logger.info("Initializing BigQuery schema")
        tables = self.bq_schema.create_all_tables()
        logger.info(f"BigQuery initialization complete: {len(tables)} tables ready")
    
    def _prepare_pr_rows(self, pr_data_list: List[PullRequestData]) -> List[Dict[str, Any]]:
        """Prepare PR data for BigQuery insertion"""
        rows = []
        ingestion_timestamp = datetime.now(timezone.utc)
        
        for pr in pr_data_list:
            # Compute proper PR state (open/merged/closed)
            if pr.is_merged:
                pr_state = "merged"
            elif pr.state == "closed":
                pr_state = "closed"
            else:
                pr_state = "open"
            
            row = {
                "pr_number": pr.pr_number,
                "repository": pr.repository,
                "organization": pr.organization,
                "title": pr.title,
                "state": pr.state,  # GitHub API state (open/closed)
                "pr_state": pr_state,  # Computed state (open/merged/closed)
                "author": pr.author,
                "author_type": pr.author_type,
                "created_at": pr.created_at.isoformat(),
                "updated_at": pr.updated_at.isoformat(),
                "closed_at": pr.closed_at.isoformat() if pr.closed_at else None,
                "merged_at": pr.merged_at.isoformat() if pr.merged_at else None,
                "url": pr.url,
                "additions": pr.additions,
                "deletions": pr.deletions,
                "changed_files": pr.changed_files,
                "labels": pr.labels,
                "size_label": pr.size_label,
                "commit_count": pr.commit_count,
                "review_count": pr.review_count,
                "review_comment_count": pr.review_comment_count,
                "issue_comment_count": pr.issue_comment_count,
                "is_draft": pr.is_draft,
                "is_merged": pr.is_merged,
                "merge_commit_sha": pr.merge_commit_sha,
                "base_ref": pr.base_ref,
                "head_ref": pr.head_ref,
                "ingestion_timestamp": ingestion_timestamp.isoformat(),
            }
            rows.append(row)
        
        return rows
    
    def _prepare_commit_rows(self, pr_data_list: List[PullRequestData]) -> List[Dict[str, Any]]:
        """Prepare commit data for BigQuery insertion"""
        rows = []
        ingestion_timestamp = datetime.now(timezone.utc)
        
        for pr in pr_data_list:
            for commit in pr.commits:
                commit_info = commit.get('commit', {})
                author_info = commit_info.get('author', {})
                committer_info = commit_info.get('committer', {})
                
                # Parse commit date
                commit_date = commit_info.get('committer', {}).get('date')
                if commit_date:
                    commit_date = datetime.fromisoformat(commit_date.replace('Z', '+00:00')).isoformat()
                
                author_date = author_info.get('date')
                if author_date:
                    author_date = datetime.fromisoformat(author_date.replace('Z', '+00:00')).isoformat()
                
                row = {
                    "sha": commit.get('sha', ''),
                    "pr_number": pr.pr_number,
                    "repository": pr.repository,
                    "organization": pr.organization,
                    "author": author_info.get('name'),
                    "author_email": author_info.get('email'),
                    "committer": committer_info.get('name'),
                    "committer_email": committer_info.get('email'),
                    "message": commit_info.get('message', ''),
                    "commit_date": commit_date,
                    "author_date": author_date,
                    "url": commit.get('html_url', ''),
                    "ingestion_timestamp": ingestion_timestamp.isoformat(),
                }
                rows.append(row)
        
        return rows
    
    def _prepare_review_rows(self, pr_data_list: List[PullRequestData]) -> List[Dict[str, Any]]:
        """Prepare review data for BigQuery insertion"""
        rows = []
        ingestion_timestamp = datetime.now(timezone.utc)
        
        for pr in pr_data_list:
            for review in pr.reviews:
                user = review.get('user') or {}  # Handle None for deleted users
                submitted_at = review.get('submitted_at')
                if submitted_at:
                    submitted_at = datetime.fromisoformat(submitted_at.replace('Z', '+00:00')).isoformat()
                
                row = {
                    "review_id": review.get('id', 0),
                    "pr_number": pr.pr_number,
                    "repository": pr.repository,
                    "organization": pr.organization,
                    "reviewer": user.get('login', 'deleted-user') if user else 'deleted-user',
                    "reviewer_type": user.get('type', 'User') if user else 'User',
                    "state": review.get('state', 'unknown'),
                    "body": review.get('body'),
                    "submitted_at": submitted_at,
                    "commit_id": review.get('commit_id'),
                    "url": review.get('html_url', ''),
                    "ingestion_timestamp": ingestion_timestamp.isoformat(),
                }
                rows.append(row)
        
        return rows
    
    def _prepare_review_comment_rows(self, pr_data_list: List[PullRequestData]) -> List[Dict[str, Any]]:
        """Prepare review comment data for BigQuery insertion"""
        rows = []
        ingestion_timestamp = datetime.now(timezone.utc)
        
        for pr in pr_data_list:
            for comment in pr.review_comments:
                user = comment.get('user') or {}  # Handle None for deleted users
                created_at = datetime.fromisoformat(comment['created_at'].replace('Z', '+00:00')).isoformat()
                updated_at = datetime.fromisoformat(comment['updated_at'].replace('Z', '+00:00')).isoformat()
                
                row = {
                    "comment_id": comment.get('id', 0),
                    "pr_number": pr.pr_number,
                    "repository": pr.repository,
                    "organization": pr.organization,
                    "author": user.get('login', 'deleted-user') if user else 'deleted-user',
                    "author_type": user.get('type', 'User') if user else 'User',
                    "body": comment.get('body'),
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "path": comment.get('path'),
                    "position": comment.get('position'),
                    "commit_id": comment.get('commit_id'),
                    "url": comment.get('html_url', ''),
                    "ingestion_timestamp": ingestion_timestamp.isoformat(),
                }
                rows.append(row)
        
        return rows
    
    def _prepare_issue_comment_rows(self, pr_data_list: List[PullRequestData]) -> List[Dict[str, Any]]:
        """Prepare issue comment data for BigQuery insertion"""
        rows = []
        ingestion_timestamp = datetime.now(timezone.utc)
        
        for pr in pr_data_list:
            for comment in pr.issue_comments:
                user = comment.get('user') or {}  # Handle None for deleted users
                created_at = datetime.fromisoformat(comment['created_at'].replace('Z', '+00:00')).isoformat()
                updated_at = datetime.fromisoformat(comment['updated_at'].replace('Z', '+00:00')).isoformat()
                
                row = {
                    "comment_id": comment.get('id', 0),
                    "pr_number": pr.pr_number,
                    "repository": pr.repository,
                    "organization": pr.organization,
                    "author": user.get('login', 'deleted-user') if user else 'deleted-user',
                    "author_type": user.get('type', 'User') if user else 'User',
                    "body": comment.get('body'),
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "url": comment.get('html_url', ''),
                    "ingestion_timestamp": ingestion_timestamp.isoformat(),
                }
                rows.append(row)
        
        return rows
    
    def _get_merge_key(self, table_id: str) -> List[str]:
        """Get the unique key fields for a table"""
        merge_keys = {
            "pull_requests": ["pr_number", "repository", "organization"],
            "commits": ["sha", "pr_number", "repository", "organization"],
            "reviews": ["review_id", "repository", "organization"],
            "review_comments": ["comment_id", "repository", "organization"],
            "issue_comments": ["comment_id", "repository", "organization"],
        }
        return merge_keys.get(table_id, [])
    
    def _upsert_rows(self, table_id: str, rows: List[Dict[str, Any]]) -> int:
        """Upsert rows into BigQuery table using MERGE to avoid duplicates"""
        if not rows:
            logger.info(f"No rows to upsert into {table_id}")
            return 0
        
        table_ref = self.bq_schema.get_table_reference(table_id)
        
        # Get merge keys for this table
        merge_keys = self._get_merge_key(table_id)
        if not merge_keys:
            logger.warning(f"No merge keys defined for {table_id}, using insert")
            return self._insert_rows(table_id, rows)
        
        # Deduplicate rows by merge keys (MERGE requires unique source rows)
        # Keep the last occurrence of each unique key combination
        seen_keys = {}
        deduplicated_rows = []
        for row in rows:
            # Create a key from merge key fields
            key_tuple = tuple(row.get(key) for key in merge_keys)
            seen_keys[key_tuple] = row
        
        deduplicated_rows = list(seen_keys.values())
        
        if len(deduplicated_rows) < len(rows):
            logger.info(f"Deduplicated {len(rows)} rows to {len(deduplicated_rows)} rows for {table_id}")
        
        logger.info(f"Upserting {len(deduplicated_rows)} rows into {table_ref}")
        
        # Create a temporary table with the new data
        temp_table_id = f"{table_id}_temp_{int(datetime.now(timezone.utc).timestamp())}"
        temp_table_ref = f"{self.config.bigquery_project_id}.{self.config.bigquery_dataset_id}.{temp_table_id}"
        
        try:
            # Create temporary table with same schema
            source_table = self.bq_client.get_table(table_ref)
            temp_table = bigquery.Table(temp_table_ref, schema=source_table.schema)
            temp_table = self.bq_client.create_table(temp_table)
            
            # Insert deduplicated data into temporary table
            errors = self.bq_client.insert_rows_json(temp_table_ref, deduplicated_rows)
            if errors:
                logger.error(f"Errors inserting into temp table: {errors}")
                self.bq_client.delete_table(temp_table_ref)
                return 0
            
            # Build MERGE query
            merge_condition = " AND ".join([f"target.{key} = source.{key}" for key in merge_keys])
            
            # Get all column names from schema
            columns = [field.name for field in source_table.schema]
            update_set = ", ".join([f"{col} = source.{col}" for col in columns if col not in merge_keys])
            insert_cols = ", ".join(columns)
            insert_vals = ", ".join([f"source.{col}" for col in columns])
            
            merge_query = f"""
            MERGE `{table_ref}` AS target
            USING `{temp_table_ref}` AS source
            ON {merge_condition}
            WHEN MATCHED THEN
                UPDATE SET {update_set}
            WHEN NOT MATCHED THEN
                INSERT ({insert_cols})
                VALUES ({insert_vals})
            """
            
            # Execute MERGE
            query_job = self.bq_client.query(merge_query)
            query_job.result()  # Wait for completion
            
            # Get number of rows affected
            rows_affected = query_job.num_dml_affected_rows or len(deduplicated_rows)
            
            # Clean up temporary table
            self.bq_client.delete_table(temp_table_ref)
            
            logger.info(f"Successfully upserted {rows_affected} rows into {table_id}")
            return rows_affected
            
        except Exception as e:
            logger.error(f"Error during upsert: {e}")
            # Try to clean up temp table
            try:
                self.bq_client.delete_table(temp_table_ref)
            except:
                pass
            return 0
    
    def _insert_rows(self, table_id: str, rows: List[Dict[str, Any]]) -> int:
        """Insert rows into BigQuery table (direct insert, may create duplicates)"""
        if not rows:
            logger.info(f"No rows to insert into {table_id}")
            return 0
        
        table_ref = self.bq_schema.get_table_reference(table_id)
        logger.info(f"Inserting {len(rows)} rows into {table_ref}")
        
        errors = self.bq_client.insert_rows_json(table_ref, rows)
        
        if errors:
            logger.error(f"Errors inserting into {table_id}: {errors}")
            return 0
        
        logger.info(f"Successfully inserted {len(rows)} rows into {table_id}")
        return len(rows)
    
    def persist_to_gcs(self, pr_data: Dict[str, List[PullRequestData]], 
                      collection_id: Optional[str] = None) -> Dict[str, List[str]]:
        """
        Persist collected data to GCS
        
        Args:
            pr_data: Dictionary mapping repository names to lists of PullRequestData
            collection_id: Optional collection identifier for tracking
        
        Returns:
            Dictionary with lists of blob paths per repository
        """
        if not self.storage:
            raise ValueError("GCS storage not configured. Set persist_to_gcs=True")
        
        logger.info("Persisting data to GCS")
        
        if collection_id is None:
            collection_id = datetime.now(timezone.utc).isoformat()
        
        blob_paths = {}
        timestamp = collection_id
        
        for repo, pr_list in pr_data.items():
            if not pr_list:
                continue
            
            logger.info(f"Persisting {len(pr_list)} PRs for {repo}")
            
            # Convert PR data to dictionaries
            pr_dicts = [pr.to_dict() for pr in pr_list]
            
            # Write PR data
            pr_paths = self.storage.write_data_chunks(
                self.config.github_org,
                repo,
                "pull_requests",
                pr_dicts,
                chunk_size=self.config.gcs_chunk_size,
                timestamp=timestamp
            )
            
            # Prepare and write commits
            commit_rows = self._prepare_commit_rows(pr_list)
            commit_paths = self.storage.write_data_chunks(
                self.config.github_org,
                repo,
                "commits",
                commit_rows,
                chunk_size=self.config.gcs_chunk_size,
                timestamp=timestamp
            )
            
            # Prepare and write reviews
            review_rows = self._prepare_review_rows(pr_list)
            review_paths = self.storage.write_data_chunks(
                self.config.github_org,
                repo,
                "reviews",
                review_rows,
                chunk_size=self.config.gcs_chunk_size,
                timestamp=timestamp
            )
            
            # Prepare and write review comments
            review_comment_rows = self._prepare_review_comment_rows(pr_list)
            review_comment_paths = self.storage.write_data_chunks(
                self.config.github_org,
                repo,
                "review_comments",
                review_comment_rows,
                chunk_size=self.config.gcs_chunk_size,
                timestamp=timestamp
            )
            
            # Prepare and write issue comments
            issue_comment_rows = self._prepare_issue_comment_rows(pr_list)
            issue_comment_paths = self.storage.write_data_chunks(
                self.config.github_org,
                repo,
                "issue_comments",
                issue_comment_rows,
                chunk_size=self.config.gcs_chunk_size,
                timestamp=timestamp
            )
            
            blob_paths[repo] = {
                "pull_requests": pr_paths,
                "commits": commit_paths,
                "reviews": review_paths,
                "review_comments": review_comment_paths,
                "issue_comments": issue_comment_paths
            }
        
        logger.info(f"Data persisted to GCS for {len(blob_paths)} repositories")
        return blob_paths
    
    def publish_to_bigquery(self, pr_data: Dict[str, List[PullRequestData]]) -> Dict[str, int]:
        """
        Publish collected data to BigQuery
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        logger.info("Publishing data to BigQuery")
        
        # Flatten all PR data
        all_prs = []
        for repo_prs in pr_data.values():
            all_prs.extend(repo_prs)
        
        if not all_prs:
            logger.warning("No PR data to publish")
            return {}
        
        counts = {}
        
        # Upsert PRs (avoid duplicates)
        pr_rows = self._prepare_pr_rows(all_prs)
        counts['pull_requests'] = self._upsert_rows('pull_requests', pr_rows)
        
        # Upsert commits (avoid duplicates)
        commit_rows = self._prepare_commit_rows(all_prs)
        counts['commits'] = self._upsert_rows('commits', commit_rows)
        
        # Upsert reviews (avoid duplicates)
        review_rows = self._prepare_review_rows(all_prs)
        counts['reviews'] = self._upsert_rows('reviews', review_rows)
        
        # Upsert review comments (avoid duplicates)
        review_comment_rows = self._prepare_review_comment_rows(all_prs)
        counts['review_comments'] = self._upsert_rows('review_comments', review_comment_rows)
        
        # Upsert issue comments (avoid duplicates)
        issue_comment_rows = self._prepare_issue_comment_rows(all_prs)
        counts['issue_comments'] = self._upsert_rows('issue_comments', issue_comment_rows)
        
        logger.info(f"Publishing complete: {counts}")
        return counts
    
    def load_from_gcs_and_publish(self, repo: Optional[str] = None,
                                  date_filter: Optional[str] = None) -> Dict[str, int]:
        """
        Load data from GCS and publish to BigQuery
        
        Args:
            repo: Optional repository name to load (if None, load all)
            date_filter: Optional date filter (YYYY-MM-DD)
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        if not self.storage:
            raise ValueError("GCS storage not configured")
        
        logger.info(f"Loading data from GCS for org: {self.config.github_org}")
        
        # Determine which repositories to process
        if repo:
            repos_to_process = [repo]
        else:
            repos_to_process = self.storage.list_repositories(self.config.github_org)
        
        logger.info(f"Processing {len(repos_to_process)} repositories")
        
        counts = {}
        data_types = ["pull_requests", "commits", "reviews", "review_comments", "issue_comments"]
        
        for data_type in data_types:
            all_rows = []
            
            for repo_name in repos_to_process:
                # List all data files for this repo and data type
                blob_paths = self.storage.list_data_files(
                    self.config.github_org,
                    repo_name,
                    data_type,
                    date_filter
                )
                
                logger.info(f"Found {len(blob_paths)} {data_type} files for {repo_name}")
                
                # Read and accumulate data
                for blob_path in blob_paths:
                    blob_data = self.storage.read_blob(blob_path)
                    if blob_data and 'data' in blob_data:
                        all_rows.extend(blob_data['data'])
            
            # Upsert into BigQuery (avoid duplicates)
            if all_rows:
                count = self._upsert_rows(data_type, all_rows)
                counts[data_type] = count
            else:
                counts[data_type] = 0
        
        logger.info(f"Loaded and published data from GCS: {counts}")
        return counts
    
    def _print_dry_run_summary(self, pr_data: Dict[str, List[PullRequestData]]):
        """Print summary of what would be collected in dry run mode"""
        logger.info("="*80)
        logger.info("DRY RUN SUMMARY")
        logger.info("="*80)
        
        total_prs = 0
        total_commits = 0
        total_reviews = 0
        total_review_comments = 0
        total_issue_comments = 0
        
        for repo, prs in pr_data.items():
            repo_commits = sum(len(pr.commits) for pr in prs if pr.commits)
            repo_reviews = sum(len(pr.reviews) for pr in prs if pr.reviews)
            repo_review_comments = sum(len(pr.review_comments) for pr in prs if pr.review_comments)
            repo_issue_comments = sum(len(pr.issue_comments) for pr in prs if pr.issue_comments)
            
            total_prs += len(prs)
            total_commits += repo_commits
            total_reviews += repo_reviews
            total_review_comments += repo_review_comments
            total_issue_comments += repo_issue_comments
            
            logger.info(f"\nRepository: {repo}")
            logger.info(f"  Pull Requests: {len(prs)}")
            logger.info(f"  Commits: {repo_commits}")
            logger.info(f"  Reviews: {repo_reviews}")
            logger.info(f"  Review Comments: {repo_review_comments}")
            logger.info(f"  Issue Comments: {repo_issue_comments}")
            
            # Show sample PRs
            if prs:
                logger.info(f"  Sample PRs:")
                for pr in prs[:3]:  # Show first 3 PRs
                    logger.info(f"    - #{pr.pr_number}: {pr.title[:60]}...")
                    logger.info(f"      Author: {pr.author}, State: {pr.state}")
                    logger.info(f"      +{pr.additions}/-{pr.deletions} lines")
        
        logger.info("\n" + "="*80)
        logger.info("TOTALS")
        logger.info("="*80)
        logger.info(f"Repositories: {len(pr_data)}")
        logger.info(f"Pull Requests: {total_prs}")
        logger.info(f"Commits: {total_commits}")
        logger.info(f"Reviews: {total_reviews}")
        logger.info(f"Review Comments: {total_review_comments}")
        logger.info(f"Issue Comments: {total_issue_comments}")
        logger.info("="*80)
        logger.info("\n⚠️  DRY RUN MODE: No data was written to GCS or BigQuery")
        logger.info("="*80)
    
    def _save_partial_progress(self, checkpoint_id: str, repo_name: str, pr_numbers: List[int]):
        """Save partial progress for a repository"""
        self.checkpoint_mgr.update_checkpoint(
            checkpoint_id,
            partial_progress={repo_name: pr_numbers}
        )
        logger.debug(f"💾 Saved partial progress: {repo_name} - {len(pr_numbers)} PRs")
    
    def _persist_repo_incrementally(self, checkpoint_id: str, repo_name: str, 
                                    pr_list: List[PullRequestData]) -> Dict[str, int]:
        """
        Persist a single repository's data to GCS and BigQuery incrementally
        
        Args:
            checkpoint_id: Checkpoint identifier
            repo_name: Full repository name (org/repo)
            pr_list: List of PRs for this repository
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        if not pr_list:
            logger.info(f"📦 No data to persist for {repo_name}")
            self.checkpoint_mgr.mark_repo_completed(checkpoint_id, repo_name)
            return {}
        
        try:
            logger.info(f"📦 Persisting {len(pr_list)} PRs from {repo_name} to GCS...")
            
            # Persist to GCS
            pr_data = {repo_name: pr_list}
            blob_paths = self.persist_to_gcs(pr_data, checkpoint_id)
            logger.info(f"✅ Persisted {repo_name} to GCS")
            
            # Immediately publish to BigQuery
            logger.info(f"💾 Publishing {repo_name} to BigQuery...")
            counts = self.publish_to_bigquery(pr_data)
            logger.info(f"✅ Published {repo_name} to BigQuery: {counts}")
            
            # Mark repo as completed in checkpoint
            self.checkpoint_mgr.mark_repo_completed(checkpoint_id, repo_name)
            logger.info(f"✅ [{repo_name}] Complete and checkpointed")
            
            return counts
            
        except Exception as e:
            logger.error(f"❌ Error persisting {repo_name}: {e}")
            self.checkpoint_mgr.mark_repo_failed(checkpoint_id, repo_name, str(e))
            return {}
    
    def collect_and_publish(self,
                           since: Optional[datetime] = None,
                           until: Optional[datetime] = None,
                           repo_filter: Optional[List[str]] = None,
                           checkpoint_id: Optional[str] = None,
                           resume: bool = False,
                           filter_by_created: bool = False) -> Dict[str, int]:
        """
        Collect data from GitHub and publish to BigQuery (optionally via GCS)
        
        Args:
            since: Only collect data updated/created after this date
            until: Only collect data updated/created before this date
            repo_filter: Optional list of repository names to collect
            checkpoint_id: Optional checkpoint identifier (UUID)
            resume: Whether to resume from a checkpoint
            filter_by_created: If True, filter by created_at instead of updated_at
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        logger.info(f"Starting collection for organization: {self.config.github_org}")
        logger.info(f"Date range: {since} to {until}")
        
        if self.config.dry_run:
            logger.warning("🔍 DRY RUN MODE ENABLED - No data will be written to GCS or BigQuery")
        
        # Handle checkpoint
        if resume and checkpoint_id:
            # Resume from specified checkpoint
            logger.info(f"♻️  Attempting to resume from checkpoint: {checkpoint_id}")
        elif resume:
            # Try to resume from active checkpoint
            checkpoint_id = self.checkpoint_mgr.get_active_checkpoint()
            if checkpoint_id:
                logger.info(f"♻️  Found active checkpoint: {checkpoint_id}")
            else:
                logger.info("No active checkpoint found, starting fresh")
                resume = False
        
        if not checkpoint_id and not self.config.dry_run:
            # Create new checkpoint
            repos_list = repo_filter if repo_filter else []
            checkpoint_id = self.checkpoint_mgr.create_checkpoint(
                repos_list,
                {
                    'since': since.isoformat() if since else None,
                    'until': until.isoformat() if until else None
                }
            )
        
        logger.info(f"📋 Checkpoint ID: {checkpoint_id}")
        
        # Load completed repos if resuming
        completed_repos = set()
        if resume and checkpoint_id and not self.config.dry_run:
            completed_repos = self.checkpoint_mgr.get_completed_repos(checkpoint_id)
            if completed_repos:
                logger.info(f"♻️  Resuming - skipping {len(completed_repos)} completed repos: {list(completed_repos)}")
        
        # Fetch data from GitHub WITH incremental persistence callback
        if self.config.persist_to_gcs and self.storage and not self.config.dry_run:
            # Use incremental persistence
            return self._collect_with_incremental_persistence(
                since, until, repo_filter, checkpoint_id, completed_repos, filter_by_created
            )
        else:
            # Original behavior: fetch all then persist
            pr_data = self.fetcher.fetch_organization_prs(
                self.config.github_org,
                since=since,
                until=until,
                parallel=True,
                repo_filter=repo_filter,
                filter_by_created=filter_by_created
            )
            
            # Filter out already completed repos if resuming
            if completed_repos:
                pr_data = {repo: prs for repo, prs in pr_data.items() if repo not in completed_repos}
                logger.info(f"After filtering completed repos: {len(pr_data)} repos remaining")
            
            # DRY RUN: Just show summary and return
            if self.config.dry_run:
                self._print_dry_run_summary(pr_data)
                # Return estimated counts
                all_prs = [pr for prs in pr_data.values() for pr in prs]
                return {
                    'pull_requests': len(all_prs),
                    'commits': sum(len(pr.commits) for pr in all_prs if pr.commits),
                    'reviews': sum(len(pr.reviews) for pr in all_prs if pr.reviews),
                    'review_comments': sum(len(pr.review_comments) for pr in all_prs if pr.review_comments),
                    'issue_comments': sum(len(pr.issue_comments) for pr in all_prs if pr.issue_comments),
                }
            
            # Direct publish to BigQuery (old behavior)
            counts = self.publish_to_bigquery(pr_data)
            return counts
    
    def _collect_with_incremental_persistence(self, since, until, repo_filter, 
                                             checkpoint_id, completed_repos, filter_by_created=False):
        """Collect data with incremental persistence per repository"""
        from concurrent.futures import ThreadPoolExecutor, as_completed
        
        logger.info("🔄 Using INCREMENTAL persistence mode - data saved as each repo completes")
        
        # Parse repos to fetch
        repos_to_fetch = []
        if repo_filter:
            for repo_ref in repo_filter:
                owner, repo = self.fetcher.parse_repo_reference(repo_ref)
                if owner is None:
                    owner = self.config.github_org
                full_name = f"{owner}/{repo}"
                if full_name not in completed_repos:
                    repos_to_fetch.append({'owner': owner, 'name': repo, 'full_name': full_name})
                else:
                    logger.info(f"⏭️  Skipping completed repo: {full_name}")
        else:
            repos = self.fetcher.fetch_organization_repos(self.config.github_org)
            repos_to_fetch = [
                {'owner': self.config.github_org, 'name': r['name'], 
                 'full_name': f"{self.config.github_org}/{r['name']}"} 
                for r in repos
                if f"{self.config.github_org}/{r['name']}" not in completed_repos
            ]
        
        if not repos_to_fetch:
            logger.info("✅ All repositories already completed!")
            return {}
        
        logger.info(f"📊 Fetching and persisting {len(repos_to_fetch)} repositories incrementally")
        
        # Aggregate counts
        total_counts = {
            'pull_requests': 0,
            'commits': 0,
            'reviews': 0,
            'review_comments': 0,
            'issue_comments': 0
        }
        
        # Process repos in parallel, persisting each one immediately
        num_workers = min(self.config.max_workers, len(repos_to_fetch))
        with ThreadPoolExecutor(max_workers=num_workers) as executor:
            future_to_repo = {}
            
            for repo in repos_to_fetch:
                repo_full_name = repo['full_name']
                
                # Check for partial progress
                skip_pr_numbers = self.checkpoint_mgr.get_partial_progress(checkpoint_id, repo_full_name)
                
                # Create checkpoint callback for this repo
                def make_checkpoint_callback(repo_name, ckpt_id):
                    def callback(pr_numbers):
                        self._save_partial_progress(ckpt_id, repo_name, pr_numbers)
                    return callback
                
                # Create batch write callback for incremental BigQuery writes
                def make_batch_write_callback(repo_name, ckpt_id):
                    def callback(pr_batch):
                        logger.info(f"  📊 [{repo_name}] Writing batch of {len(pr_batch)} PRs to GCS + BigQuery")
                        # Write to GCS
                        pr_data = {repo_name: pr_batch}
                        self.persist_to_gcs(pr_data, ckpt_id)
                        # Write to BigQuery
                        self.publish_to_bigquery(pr_data)
                    return callback
                
                future = executor.submit(
                    self.fetcher.fetch_repository_prs,
                    repo['owner'],
                    repo['name'],
                    since,
                    until,
                    parallel=True,
                    skip_pr_numbers=skip_pr_numbers if skip_pr_numbers else None,
                    checkpoint_callback=make_checkpoint_callback(repo_full_name, checkpoint_id),
                    batch_write_callback=make_batch_write_callback(repo_full_name, checkpoint_id),
                    batch_size=self.config.incremental_batch_size,
                    filter_by_created=filter_by_created
                )
                future_to_repo[future] = repo
            
            completed = len(completed_repos)
            total = len(repos_to_fetch) + completed
            
            for future in as_completed(future_to_repo):
                repo = future_to_repo[future]
                repo_full_name = repo['full_name']
                completed += 1
                
                try:
                    prs = future.result()
                    logger.info(f"✅ [{completed}/{total}] Completed {repo_full_name} - {len(prs)} PRs total (written in batches)")
                    
                    # Mark repo as completed in checkpoint (data already written in batches)
                    self.checkpoint_mgr.mark_repo_completed(checkpoint_id, repo_full_name)
                    
                    # Estimate counts (actual counts already written incrementally)
                    repo_counts = {
                        'pull_requests': len(prs),
                        'commits': sum(len(pr.commits) for pr in prs if pr.commits),
                        'reviews': sum(len(pr.reviews) for pr in prs if pr.reviews),
                        'review_comments': sum(len(pr.review_comments) for pr in prs if pr.review_comments),
                        'issue_comments': sum(len(pr.issue_comments) for pr in prs if pr.issue_comments),
                    }
                    
                    # Aggregate counts
                    for key in total_counts:
                        total_counts[key] += repo_counts.get(key, 0)
                    
                except Exception as e:
                    logger.error(f"❌ [{completed}/{total}] Error processing {repo_full_name}: {e}", 
                               exc_info=True)
                    self.checkpoint_mgr.mark_repo_failed(checkpoint_id, repo_full_name, str(e))
        
        logger.info(f"🎉 Collection complete! Total: {total_counts}")
        return total_counts
    
    def backfill(self, days: int = 180, repo_filter: Optional[List[str]] = None) -> Dict[str, int]:
        """
        Backfill historical data
        
        Args:
            days: Number of days to backfill
            repo_filter: Optional list of repository names to backfill
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        logger.info(f"Starting backfill for {days} days")
        
        until = datetime.now(timezone.utc)
        since = until - timedelta(days=days)
        
        return self.collect_and_publish(since=since, until=until, repo_filter=repo_filter)
    
    def incremental_collect(self, hours: int = 6, repo_filter: Optional[List[str]] = None) -> Dict[str, int]:
        """
        Collect data from the last N hours
        
        Args:
            hours: Number of hours to look back
            repo_filter: Optional list of repository names to collect
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        logger.info(f"Starting incremental collection for last {hours} hours")
        
        until = datetime.now(timezone.utc)
        since = until - timedelta(hours=hours)
        
        return self.collect_and_publish(since=since, until=until, repo_filter=repo_filter)
    
    def reingest_from_cache(self, 
                           since: Optional[datetime] = None,
                           until: Optional[datetime] = None,
                           repo_filter: Optional[List[str]] = None,
                           filter_by_created: bool = True) -> Dict[str, int]:
        """
        Load cached PRs, filter by date, and re-ingest into BigQuery
        
        This is useful when you want to re-filter cached data by created_at
        instead of updated_at without re-fetching from GitHub API.
        
        Args:
            since: Filter PRs created/updated after this date
            until: Filter PRs created/updated before this date
            repo_filter: Optional list of repository references to process
            filter_by_created: If True, filter by created_at, else by updated_at
        
        Returns:
            Dictionary with counts of inserted rows per table
        """
        logger.info("🔄 Re-ingesting from cache")
        logger.info(f"Filtering by {'created_at' if filter_by_created else 'updated_at'}")
        if since:
            logger.info(f"Since: {since}")
        if until:
            logger.info(f"Until: {until}")
        
        # Parse repos to process
        repos_to_process = []
        if repo_filter:
            for repo_ref in repo_filter:
                owner, repo = self.fetcher.parse_repo_reference(repo_ref)
                if owner is None:
                    owner = self.config.github_org
                repos_to_process.append({'owner': owner, 'name': repo, 'full_name': f"{owner}/{repo}"})
        else:
            # Get all repos that have cache
            cache_dir = Path(".pr_cache")
            if cache_dir.exists():
                for owner_dir in cache_dir.iterdir():
                    if owner_dir.is_dir():
                        for repo_dir in owner_dir.iterdir():
                            if repo_dir.is_dir() and any(repo_dir.glob("pr_*.json")):
                                repos_to_process.append({
                                    'owner': owner_dir.name,
                                    'name': repo_dir.name,
                                    'full_name': f"{owner_dir.name}/{repo_dir.name}"
                                })
        
        if not repos_to_process:
            logger.warning("No cached repositories found")
            return {}
        
        logger.info(f"Processing {len(repos_to_process)} repositories from cache")
        
        all_pr_data = {}
        
        for repo in repos_to_process:
            owner = repo['owner']
            repo_name = repo['name']
            repo_full_name = repo['full_name']
            
            # Load all cached PRs for this repo
            if not self.fetcher.pr_cache:
                logger.warning("PR cache is disabled. Cannot re-ingest from cache.")
                return {}
            
            cached_prs = self.fetcher.pr_cache.load_all_cached_prs(owner, repo_name)
            
            if not cached_prs:
                logger.info(f"⏭️  No cached PRs found for {repo_full_name}")
                continue
            
            # Convert to PullRequestData and filter by date
            pr_data_list = []
            for pr_dict in cached_prs:
                try:
                    pr_data = self.fetcher._pr_dict_to_data(pr_dict, owner, repo_name)
                    
                    # Filter by date
                    if filter_by_created:
                        pr_date = pr_data.created_at
                    else:
                        pr_date = pr_data.updated_at
                    
                    if since and pr_date < since:
                        continue
                    if until and pr_date > until:
                        continue
                    
                    pr_data_list.append(pr_data)
                except Exception as e:
                    logger.warning(f"Failed to process cached PR: {e}")
                    continue
            
            if pr_data_list:
                all_pr_data[repo_full_name] = pr_data_list
                logger.info(f"✅ Filtered {len(pr_data_list)}/{len(cached_prs)} PRs from cache for {repo_full_name}")
            else:
                logger.info(f"⏭️  No PRs matched date filter for {repo_full_name}")
        
        if not all_pr_data:
            logger.warning("No PRs matched the date filters")
            return {}
        
        # Publish to BigQuery
        logger.info("💾 Publishing filtered PRs to BigQuery...")
        counts = self.publish_to_bigquery(all_pr_data)
        logger.info(f"✅ Re-ingestion complete! Published: {counts}")
        
        return counts

