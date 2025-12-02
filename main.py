#!/usr/bin/env python3
"""
GitHub Stats Collector - Main Entry Point

This is the main entry point for the GitHub stats collector application.
It supports different modes: initialization, backfill, and incremental collection.
"""
import argparse
import logging
import sys
from datetime import datetime, timezone, timedelta
from typing import Optional

from config import Config
from modules.collector import GitHubCollector


def setup_logging(verbose: bool = False):
    """Configure logging"""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler('github_collector.log')
        ]
    )


def initialize_command(config: Config):
    """Initialize BigQuery schema"""
    logger = logging.getLogger(__name__)
    logger.info("Initializing BigQuery schema...")
    
    collector = GitHubCollector(config)
    collector.initialize_bigquery()
    
    logger.info("Initialization complete!")


def backfill_command(config: Config, days: int, repos: Optional[str] = None):
    """Backfill historical data"""
    logger = logging.getLogger(__name__)
    logger.info(f"Starting backfill for {days} days...")
    
    repo_filter = None
    if repos:
        repo_filter = [r.strip() for r in repos.split(',')]
        logger.info(f"Filtering repositories: {repo_filter}")
    
    collector = GitHubCollector(config)
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    # Run backfill
    counts = collector.backfill(days=days, repo_filter=repo_filter)
    
    logger.info("Backfill complete!")
    logger.info(f"Summary: {counts}")


def collect_command(config: Config, 
                   since: Optional[str] = None,
                   until: Optional[str] = None,
                   hours: Optional[int] = None,
                   repos: Optional[str] = None,
                   filter_by_created: bool = False):
    """Collect data for a specific date range or time period"""
    logger = logging.getLogger(__name__)
    
    repo_filter = None
    if repos:
        repo_filter = [r.strip() for r in repos.split(',')]
        logger.info(f"Filtering repositories: {repo_filter}")
    
    collector = GitHubCollector(config)
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    # Determine date range
    if hours:
        logger.info(f"Collecting data from last {hours} hours...")
        counts = collector.incremental_collect(hours=hours, repo_filter=repo_filter)
    else:
        since_dt = None
        until_dt = None
        
        if since:
            since_dt = datetime.fromisoformat(since.replace('Z', '+00:00'))
            logger.info(f"Since: {since_dt}")
        
        if until:
            until_dt = datetime.fromisoformat(until.replace('Z', '+00:00'))
            logger.info(f"Until: {until_dt}")
        
        if not since_dt and not until_dt:
            # Default to last 24 hours if no range specified
            until_dt = datetime.now(timezone.utc)
            since_dt = until_dt - timedelta(hours=24)
            logger.info(f"No date range specified, using last 24 hours")
        elif since_dt and not until_dt:
            # If only since is specified, default until to now
            until_dt = datetime.now(timezone.utc)
            logger.info(f"Until not specified, defaulting to now: {until_dt}")
        
        date_field = "created_at" if filter_by_created else "updated_at"
        logger.info(f"Filtering PRs by {date_field}")
        
        counts = collector.collect_and_publish(
            since=since_dt,
            until=until_dt,
            repo_filter=repo_filter,
            filter_by_created=filter_by_created
        )
    
    logger.info("Collection complete!")
    logger.info(f"Summary: {counts}")


def scheduled_command(config: Config, interval: int = 6, repos: Optional[str] = None):
    """Run collection on a scheduled interval"""
    import time
    logger = logging.getLogger(__name__)
    
    repo_filter = None
    if repos:
        repo_filter = [r.strip() for r in repos.split(',')]
        logger.info(f"Filtering repositories: {repo_filter}")
    
    collector = GitHubCollector(config)
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    logger.info(f"Starting scheduled collection (every {interval} hours)")
    logger.info("Press Ctrl+C to stop")
    
    try:
        while True:
            logger.info("Starting collection cycle...")
            try:
                counts = collector.incremental_collect(hours=interval, repo_filter=repo_filter)
                logger.info(f"Collection cycle complete: {counts}")
            except Exception as e:
                logger.error(f"Error during collection cycle: {e}", exc_info=True)
            
            logger.info(f"Sleeping for {interval} hours...")
            time.sleep(interval * 3600)
    
    except KeyboardInterrupt:
        logger.info("Scheduled collection stopped by user")


def load_gcs_command(config: Config, repo: Optional[str] = None, 
                    date: Optional[str] = None):
    """Load data from GCS and publish to BigQuery"""
    logger = logging.getLogger(__name__)
    
    if not config.persist_to_gcs:
        logger.error("GCS persistence is not enabled. Set PERSIST_TO_GCS=true")
        sys.exit(1)
    
    collector = GitHubCollector(config)
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    logger.info("Loading data from GCS and publishing to BigQuery...")
    counts = collector.load_from_gcs_and_publish(repo=repo, date_filter=date)
    
    logger.info("Load complete!")
    logger.info(f"Summary: {counts}")


def gcs_summary_command(config: Config):
    """Show summary of data in GCS"""
    logger = logging.getLogger(__name__)
    
    if not config.persist_to_gcs:
        logger.error("GCS persistence is not enabled. Set PERSIST_TO_GCS=true")
        sys.exit(1)
    
    from utils.storage import GCSStorage
    storage = GCSStorage(config.gcs_bucket_name, config.bigquery_project_id)
    
    logger.info("Fetching GCS data summary...")
    summary = storage.get_data_summary(config.github_org)
    
    import json
    print("\n" + "="*80)
    print("GCS DATA SUMMARY")
    print("="*80)
    print(json.dumps(summary, indent=2))
    print("="*80)


def wipe_gcs_command(config: Config, repo: str, confirm: bool = False):
    """Wipe GCS data for a repository"""
    logger = logging.getLogger(__name__)
    
    if not config.persist_to_gcs:
        logger.error("GCS persistence is not enabled. Set PERSIST_TO_GCS=true")
        sys.exit(1)
    
    if not confirm:
        logger.error("This is a destructive operation. Use --confirm to proceed.")
        logger.error(f"This will delete ALL data for {repo} from GCS bucket {config.gcs_bucket_name}")
        sys.exit(1)
    
    from utils.storage import GCSStorage
    storage = GCSStorage(config.gcs_bucket_name, config.bigquery_project_id)
    
    logger.warning(f"Deleting all data for {config.github_org}/{repo}...")
    count = storage.delete_repository_data(config.github_org, repo)
    
    logger.info(f"Deleted {count} files from GCS")


def list_checkpoints_command(config: Config):
    """List all available checkpoints"""
    logger = logging.getLogger(__name__)
    
    collector = GitHubCollector(config)
    checkpoints = collector.checkpoint_mgr.list_checkpoints()
    
    if not checkpoints:
        logger.info("No checkpoints found")
        return
    
    print("\n" + "="*100)
    print("AVAILABLE CHECKPOINTS")
    print("="*100)
    print(f"{'ID':<40} {'Created':<25} {'Total':<8} {'Done':<8} {'Failed':<8} {'Remaining':<10}")
    print("-"*100)
    
    for cp in checkpoints:
        remaining = cp['repos_total'] - cp['repos_completed'] - cp['repos_failed']
        print(f"{cp['id']:<40} {cp['created_at']:<25} {cp['repos_total']:<8} "
              f"{cp['repos_completed']:<8} {cp['repos_failed']:<8} {remaining:<10}")
    
    print("="*100)
    
    # Show active checkpoint
    active = collector.checkpoint_mgr.get_active_checkpoint()
    if active:
        print(f"\n🔖 Active checkpoint: {active}")
        print(f"\nTo resume: python main.py resume")
    else:
        print(f"\nNo active checkpoint")
    print()

def reingest_cache_command(config: Config,
                          since: Optional[str] = None,
                          until: Optional[str] = None,
                          repos: Optional[str] = None,
                          filter_by_created: bool = True):
    """Re-ingest cached PRs into BigQuery with date filtering"""
    logger = logging.getLogger(__name__)
    
    repo_filter = None
    if repos:
        repo_filter = [r.strip() for r in repos.split(',')]
        logger.info(f"Filtering repositories: {repo_filter}")
    
    collector = GitHubCollector(config)
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    # Parse date range
    since_dt = None
    until_dt = None
    
    if since:
        since_dt = datetime.fromisoformat(since.replace('Z', '+00:00'))
        logger.info(f"Since: {since_dt}")
    
    if until:
        until_dt = datetime.fromisoformat(until.replace('Z', '+00:00'))
        logger.info(f"Until: {until_dt}")
    
    date_field = "created_at" if filter_by_created else "updated_at"
    logger.info(f"Filtering PRs by {date_field}")
    
    # Re-ingest from cache
    counts = collector.reingest_from_cache(
        since=since_dt,
        until=until_dt,
        repo_filter=repo_filter,
        filter_by_created=filter_by_created
    )
    
    logger.info("Re-ingestion complete!")
    logger.info(f"Summary: {counts}")


def resume_command(config: Config, checkpoint_id: Optional[str] = None, repos: Optional[str] = None):
    """Resume a failed collection"""
    logger = logging.getLogger(__name__)
    
    if not config.persist_to_gcs:
        logger.error("GCS persistence is not enabled. Set PERSIST_TO_GCS=true")
        sys.exit(1)
    
    collector = GitHubCollector(config)
    
    # If no checkpoint ID provided, try to use active checkpoint
    if not checkpoint_id:
        checkpoint_id = collector.checkpoint_mgr.get_active_checkpoint()
        if not checkpoint_id:
            logger.error("No active checkpoint found and no checkpoint ID provided")
            logger.info("Run 'python main.py list-checkpoints' to see available checkpoints")
            sys.exit(1)
        logger.info(f"Using active checkpoint: {checkpoint_id}")
    
    # Load checkpoint
    checkpoint_data = collector.checkpoint_mgr.load_checkpoint(checkpoint_id)
    if not checkpoint_data:
        logger.error(f"Checkpoint not found: {checkpoint_id}")
        sys.exit(1)
    
    # Extract date range from checkpoint
    date_range = checkpoint_data.get('date_range', {})
    since_str = date_range.get('since')
    until_str = date_range.get('until')
    
    since = datetime.fromisoformat(since_str) if since_str else None
    until = datetime.fromisoformat(until_str) if until_str else None
    
    # Use repos from checkpoint if not specified
    if not repos:
        repo_filter = checkpoint_data.get('repositories', [])
    else:
        repo_filter = [r.strip() for r in repos.split(',')]
    
    logger.info(f"Resuming collection...")
    logger.info(f"  Date range: {since} to {until}")
    logger.info(f"  Repositories: {len(repo_filter)}")
    
    # Ensure schema is initialized
    collector.initialize_bigquery()
    
    # Resume collection
    counts = collector.collect_and_publish(
        since=since,
        until=until,
        repo_filter=repo_filter,
        checkpoint_id=checkpoint_id,
        resume=True
    )
    
    logger.info("✅ Resume complete!")
    logger.info(f"Summary: {counts}")
    
    # Clear active checkpoint if fully complete
    checkpoint_data = collector.checkpoint_mgr.load_checkpoint(checkpoint_id)
    remaining = (len(checkpoint_data.get('repositories', [])) - 
                len(checkpoint_data.get('completed_repos', [])) - 
                len(checkpoint_data.get('failed_repos', [])))
    
    if remaining == 0:
        logger.info("🎉 All repositories processed! Clearing active checkpoint")
        collector.checkpoint_mgr.clear_active_checkpoint()


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description='GitHub Stats Collector - Collect and analyze GitHub repository statistics',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  # Initialize BigQuery schema
  python main.py init

  # Backfill last 6 months of data (persists to GCS first)
  python main.py backfill --days 180

  # Backfill specific repositories
  python main.py backfill --days 90 --repos "repo1,repo2,repo3"

  # Collect data from a specific date range
  python main.py collect --since 2025-01-01 --until 2025-03-31

  # Collect data from last 12 hours
  python main.py collect --hours 12

  # Dry run - test with 5 days of data
  python main.py --dry-run backfill --days 5

  # Run scheduled collection every 6 hours
  python main.py scheduled --interval 6

  # Load data from GCS to BigQuery (for reingestion)
  python main.py load-gcs

  # Load specific repository from GCS
  python main.py load-gcs --repo my-repo --date 2025-01-01

  # Show GCS data summary
  python main.py gcs-summary

  # Wipe GCS data for a repository
  python main.py wipe-gcs --repo my-repo --confirm

  # Resume a failed collection
  python main.py resume --collection-id 2025-01-01T12:00:00+00:00

  # Re-ingest cached PRs filtered by created_at instead of updated_at
  python main.py reingest-cache --since 2025-09-27T00:00:00Z --until 2025-10-03T23:59:59Z --repos "askscio/scio" --filter-by-created

Environment Variables:
  GITHUB_TOKEN          GitHub personal access token (required)
  BIGQUERY_PROJECT_ID   BigQuery project ID (required)
  BIGQUERY_DATASET_ID   BigQuery dataset ID (default: github_stats)
  GCS_BUCKET_NAME       GCS bucket name (default: github-stats-data)
  PERSIST_TO_GCS        Persist to GCS before BigQuery (default: true)
  GITHUB_ORG            GitHub organization name (default: askscio)
  MAX_WORKERS           Number of parallel workers (default: 10)
        '''
    )
    
    parser.add_argument('-v', '--verbose', action='store_true',
                       help='Enable verbose logging')
    parser.add_argument('--dry-run', action='store_true',
                       help='Dry run mode - fetch data but don\'t write to GCS/BigQuery')
    
    subparsers = parser.add_subparsers(dest='command', help='Command to run')
    
    # Initialize command
    init_parser = subparsers.add_parser('init', help='Initialize BigQuery schema')
    
    # Backfill command
    backfill_parser = subparsers.add_parser('backfill', 
                                            help='Backfill historical data')
    backfill_parser.add_argument('--days', type=int, default=180,
                                help='Number of days to backfill (default: 180)')
    backfill_parser.add_argument('--repos', type=str,
                                help='Comma-separated list of repositories to backfill')
    
    # Collect command
    collect_parser = subparsers.add_parser('collect',
                                          help='Collect data for a date range')
    collect_parser.add_argument('--since', type=str,
                               help='Start date (ISO format: 2025-01-01T00:00:00Z)')
    collect_parser.add_argument('--until', type=str,
                               help='End date (ISO format: 2025-01-01T00:00:00Z)')
    collect_parser.add_argument('--hours', type=int,
                               help='Collect data from last N hours')
    collect_parser.add_argument('--repos', type=str,
                               help='Comma-separated list of repositories to collect')
    collect_parser.add_argument('--filter-by-created', action='store_true',
                               help='Filter PRs by created_at instead of updated_at (useful when querying by creation date)')
    
    # Scheduled command
    scheduled_parser = subparsers.add_parser('scheduled',
                                            help='Run collection on a schedule')
    scheduled_parser.add_argument('--interval', type=int, default=6,
                                 help='Collection interval in hours (default: 6)')
    scheduled_parser.add_argument('--repos', type=str,
                                 help='Comma-separated list of repositories to collect')
    
    # Load from GCS command
    load_gcs_parser = subparsers.add_parser('load-gcs',
                                           help='Load data from GCS and publish to BigQuery')
    load_gcs_parser.add_argument('--repo', type=str,
                                help='Repository name to load (loads all if not specified)')
    load_gcs_parser.add_argument('--date', type=str,
                                help='Date filter (YYYY-MM-DD)')
    
    # GCS summary command
    summary_parser = subparsers.add_parser('gcs-summary',
                                          help='Show summary of data in GCS bucket')
    
    # Wipe GCS command
    wipe_parser = subparsers.add_parser('wipe-gcs',
                                       help='Wipe GCS data for a repository')
    wipe_parser.add_argument('--repo', type=str, required=True,
                            help='Repository name to wipe')
    wipe_parser.add_argument('--confirm', action='store_true',
                            help='Confirm deletion (required)')
    
    # List checkpoints command
    list_checkpoints_parser = subparsers.add_parser('list-checkpoints',
                                                    help='List all available checkpoints')
    
    # Resume command
    resume_parser = subparsers.add_parser('resume',
                                         help='Resume a failed collection')
    resume_parser.add_argument('--checkpoint-id', type=str,
                              help='Checkpoint ID to resume (UUID). If not specified, uses active checkpoint')
    resume_parser.add_argument('--repos', type=str,
                              help='Comma-separated list of repositories to collect')
    
    # Re-ingest from cache command
    reingest_parser = subparsers.add_parser('reingest-cache',
                                           help='Re-ingest cached PRs into BigQuery with different date filtering')
    reingest_parser.add_argument('--since', type=str,
                                help='Start date (ISO format: 2025-01-01T00:00:00Z)')
    reingest_parser.add_argument('--until', type=str,
                                help='End date (ISO format: 2025-01-01T00:00:00Z)')
    reingest_parser.add_argument('--repos', type=str,
                                help='Comma-separated list of repositories to process')
    reingest_parser.add_argument('--filter-by-created', action='store_true',
                                help='Filter PRs by created_at instead of updated_at')
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        sys.exit(1)
    
    # Setup logging
    setup_logging(args.verbose)
    logger = logging.getLogger(__name__)
    
    # Load configuration
    try:
        config = Config.from_env()
        
        # Override dry_run if specified via CLI
        if args.dry_run:
            config.dry_run = True
            logger.warning("🔍 DRY RUN MODE ENABLED via command line")
        
        logger.info(f"Configuration loaded for organization: {config.github_org}")
        if config.dry_run:
            logger.warning("⚠️  Running in DRY RUN mode - no data will be written")
    except ValueError as e:
        logger.error(f"Configuration error: {e}")
        logger.error("Please set required environment variables (GITHUB_TOKEN, BIGQUERY_PROJECT_ID)")
        sys.exit(1)
    
    # Execute command
    try:
        if args.command == 'init':
            initialize_command(config)
        
        elif args.command == 'backfill':
            backfill_command(config, args.days, args.repos)
        
        elif args.command == 'collect':
            collect_command(config, args.since, args.until, args.hours, args.repos, 
                          args.filter_by_created if hasattr(args, 'filter_by_created') else False)
        
        elif args.command == 'scheduled':
            scheduled_command(config, args.interval, args.repos)
        
        elif args.command == 'load-gcs':
            load_gcs_command(config, args.repo, args.date)
        
        elif args.command == 'gcs-summary':
            gcs_summary_command(config)
        
        elif args.command == 'wipe-gcs':
            wipe_gcs_command(config, args.repo, args.confirm)
        
        elif args.command == 'list-checkpoints':
            list_checkpoints_command(config)
        
        elif args.command == 'resume':
            resume_command(config, args.checkpoint_id, args.repos)
        
        elif args.command == 'reingest-cache':
            reingest_cache_command(config, args.since, args.until, args.repos, 
                                 args.filter_by_created if hasattr(args, 'filter_by_created') else False)
        
        else:
            logger.error(f"Unknown command: {args.command}")
            sys.exit(1)
    
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == '__main__':
    main()

