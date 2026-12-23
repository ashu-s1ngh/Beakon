from app.services.github import GitHubProvider
from app.services.providers.base import LeadProvider, ProviderError, RateLimitError, TokenRefusedError
from app.services.providers.creative_jobs import CreativeJobsProvider
from app.services.providers.github_launches import GitHubLaunchesProvider
from app.services.providers.hackernews import HackerNewsProvider, HNFreelanceProvider, LaunchHNProvider, WhoIsHiringProvider
from app.services.providers.job_boards import JobBoardProvider
from app.services.providers.launches import ProductHuntProvider, VCFundingProvider
from app.services.providers.reddit import RedditProvider
from app.services.providers.rss import RSSProvider
from app.services.providers.yc import YCDirectoryProvider
from app.services.providers.youtube import YouTubeProvider

PROVIDERS: dict[str, type[LeadProvider]] = {
    "github": GitHubProvider,
    "product_hunt": ProductHuntProvider,
    "vc_funding": VCFundingProvider,
    "show_hn": HackerNewsProvider,
    "launch_hn": LaunchHNProvider,
    "hn_hiring": WhoIsHiringProvider,
    "youtube": YouTubeProvider,
    "greenhouse": JobBoardProvider,
    "reddit": RedditProvider,
    "rss": RSSProvider,
    "yc_directory": YCDirectoryProvider,
    "github_launches": GitHubLaunchesProvider,
    "creative_jobs": CreativeJobsProvider,
    "hn_freelance": HNFreelanceProvider,
}


def get_provider(source: str) -> LeadProvider:
    key = source.strip().lower()
    cls = PROVIDERS.get(key)
    if cls is None:
        raise ValueError(f"Unknown lead source: {source}")
    return cls()


def list_sources() -> list[str]:
    return list(PROVIDERS.keys())


__all__ = [
    "LeadProvider",
    "PROVIDERS",
    "ProviderError",
    "RateLimitError",
    "TokenRefusedError",
    "get_provider",
    "list_sources",
]