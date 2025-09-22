
"""
PR Review Agent - A comprehensive tool for analyzing pull requests across multiple git servers
"""

import os
import re
import ast
import json
import logging
import requests
from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, asdict
from enum import Enum
import argparse
from urllib.parse import urlparse


# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class Severity(Enum):
    """Severity levels for review comments"""
    INFO = "info"
    WARNING = "warning" 
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class ReviewComment:
    """Represents a single review comment"""
    file_path: str
    line_number: Optional[int]
    message: str
    severity: Severity
    rule_id: str
    suggestion: Optional[str] = None


@dataclass
class PRInfo:
    """Contains pull request information"""
    id: str
    title: str
    description: str
    source_branch: str
    target_branch: str
    author: str
    url: str
    files_changed: List[str]
    additions: int
    deletions: int


@dataclass
class ReviewResult:
    """Contains the complete review result"""
    pr_info: PRInfo
    comments: List[ReviewComment]
    score: float
    summary: str


class GitServerAdapter(ABC):
    """Abstract base class for git server adapters"""
    
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip('/')
        self.token = token
        self.headers = self._get_headers()
    
    @abstractmethod
    def _get_headers(self) -> Dict[str, str]:
        """Get HTTP headers for API requests"""
        pass
    
    @abstractmethod
    def fetch_pr_info(self, repo_owner: str, repo_name: str, pr_number: str) -> PRInfo:
        """Fetch pull request information"""
        pass
    
    @abstractmethod
    def fetch_pr_diff(self, repo_owner: str, repo_name: str, pr_number: str) -> str:
        """Fetch pull request diff"""
        pass
    
    @abstractmethod
    def fetch_file_content(self, repo_owner: str, repo_name: str, file_path: str, ref: str) -> str:
        """Fetch file content at specific ref"""
        pass
    
    @abstractmethod
    def post_review(self, repo_owner: str, repo_name: str, pr_number: str, 
                   comments: List[ReviewComment], summary: str) -> bool:
        """Post review comments to the PR"""
        pass


class GitHubAdapter(GitServerAdapter):
    """GitHub API adapter"""
    
    def _get_headers(self) -> Dict[str, str]:
        return {
            'Authorization': f'token {self.token}',
            'Accept': 'application/vnd.github.v3+json',
            'User-Agent': 'PR-Review-Agent'
        }
    
    def fetch_pr_info(self, repo_owner: str, repo_name: str, pr_number: str) -> PRInfo:
        url = f"{self.base_url}/repos/{repo_owner}/{repo_name}/pulls/{pr_number}"
        response = requests.get(url, headers=self.headers)
        response.raise_for_status()
        
        data = response.json()
        
        # Get list of changed files
        files_url = f"{url}/files"
        files_response = requests.get(files_url, headers=self.headers)
        files_response.raise_for_status()
        files_data = files_response.json()
        
        return PRInfo(
            id=str(data['id']),
            title=data['title'],
            description=data.get('body', ''),
            source_branch=data['head']['ref'],
            target_branch=data['base']['ref'],
            author=data['user']['login'],
            url=data['html_url'],
            files_changed=[f['filename'] for f in files_data],
            additions=data['additions'],
            deletions=data['deletions']
        )
    
    def fetch_pr_diff(self, repo_owner: str, repo_name: str, pr_number: str) -> str:
        url = f"{self.base_url}/repos/{repo_owner}/{repo_name}/pulls/{pr_number}"
        headers = {**self.headers, 'Accept': 'application/vnd.github.v3.diff'}
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        return response.text
    
    def fetch_file_content(self, repo_owner: str, repo_name: str, file_path: str, ref: str) -> str:
        url = f"{self.base_url}/repos/{repo_owner}/{repo_name}/contents/{file_path}"
        params = {'ref': ref}
        response = requests.get(url, headers=self.headers, params=params)
        response.raise_for_status()
        
        import base64
        content = base64.b64decode(response.json()['content']).decode('utf-8')
        return content
    
    def post_review(self, repo_owner: str, repo_name: str, pr_number: str,
                   comments: List[ReviewComment], summary: str) -> bool:
        url = f"{self.base_url}/repos/{repo_owner}/{repo_name}/pulls/{pr_number}/reviews"
        
        review_comments = []
        for comment in comments:
            if comment.line_number:
                review_comments.append({
                    'path': comment.file_path,
                    'line': comment.line_number,
                    'body': f"**{comment.severity.value.upper()}**: {comment.message}" + 
                           (f"\n\n*Suggestion*: {comment.suggestion}" if comment.suggestion else "")
                })
        
        data = {
            'body': summary,
            'event': 'COMMENT',
            'comments': review_comments
        }
        
        response = requests.post(url, headers=self.headers, json=data)
        return response.status_code == 200


class GitLabAdapter(GitServerAdapter):
    """GitLab API adapter"""
    
    def _get_headers(self) -> Dict[str, str]:
        return {
            'Authorization': f'Bearer {self.token}',
            'Content-Type': 'application/json'
        }
    
    def fetch_pr_info(self, repo_owner: str, repo_name: str, pr_number: str) -> PRInfo:
        project_path = f"{repo_owner}%2F{repo_name}"
        url = f"{self.base_url}/api/v4/projects/{project_path}/merge_requests/{pr_number}"
        response = requests.get(url, headers=self.headers)
        response.raise_for_status()
        
        data = response.json()
        
        # Get changed files
        changes_url = f"{url}/changes"
        changes_response = requests.get(changes_url, headers=self.headers)
        changes_response.raise_for_status()
        changes_data = changes_response.json()
        
        return PRInfo(
            id=str(data['id']),
            title=data['title'],
            description=data.get('description', ''),
            source_branch=data['source_branch'],
            target_branch=data['target_branch'],
            author=data['author']['username'],
            url=data['web_url'],
            files_changed=[change['new_path'] for change in changes_data.get('changes', [])],
            additions=0,  # GitLab doesn't provide this directly
            deletions=0   # GitLab doesn't provide this directly
        )
    
    def fetch_pr_diff(self, repo_owner: str, repo_name: str, pr_number: str) -> str:
        project_path = f"{repo_owner}%2F{repo_name}"
        url = f"{self.base_url}/api/v4/projects/{project_path}/merge_requests/{pr_number}/changes"
        response = requests.get(url, headers=self.headers)
        response.raise_for_status()
        
        data = response.json()
        diff_text = ""
        for change in data.get('changes', []):
            diff_text += change.get('diff', '')
        
        return diff_text
    
    def fetch_file_content(self, repo_owner: str, repo_name: str, file_path: str, ref: str) -> str:
        project_path = f"{repo_owner}%2F{repo_name}"
        encoded_path = file_path.replace('/', '%2F')
        url = f"{self.base_url}/api/v4/projects/{project_path}/repository/files/{encoded_path}/raw"
        params = {'ref': ref}
        response = requests.get(url, headers=self.headers, params=params)
        response.raise_for_status()
        return response.text
    
    def post_review(self, repo_owner: str, repo_name: str, pr_number: str,
                   comments: List[ReviewComment], summary: str) -> bool:
        project_path = f"{repo_owner}%2F{repo_name}"
        url = f"{self.base_url}/api/v4/projects/{project_path}/merge_requests/{pr_number}/notes"
        
        # Post summary comment
        data = {'body': summary}
        response = requests.post(url, headers=self.headers, json=data)
        
        # Post individual comments (GitLab doesn't support inline comments via API easily)
        for comment in comments:
            comment_body = f"**{comment.file_path}:{comment.line_number or 'general'}** - " + \
                          f"**{comment.severity.value.upper()}**: {comment.message}"
            if comment.suggestion:
                comment_body += f"\n\n*Suggestion*: {comment.suggestion}"
            
            data = {'body': comment_body}
            requests.post(url, headers=self.headers, json=data)
        
        return response.status_code == 201


class CodeAnalyzer:
    """Analyzes code for quality, standards, and potential issues"""
    
    def __init__(self):
        self.rules = self._load_rules()
    
    def _load_rules(self) -> Dict[str, Any]:
        """Load analysis rules"""
        return {
            'python': {
                'max_line_length': 120,
                'max_function_length': 50,
                'max_complexity': 10,
                'required_docstring': True,
                'naming_conventions': {
                    'function': r'^[a-z_][a-z0-9_]*$',
                    'class': r'^[A-Z][a-zA-Z0-9]*$',
                    'constant': r'^[A-Z_][A-Z0-9_]*$'
                }
            },
            'javascript': {
                'max_line_length': 120,
                'max_function_length': 50,
                'no_var': True,
                'semicolons': True
            }
        }
    
    def analyze_file(self, file_path: str, content: str) -> List[ReviewComment]:
        """Analyze a single file and return review comments"""
        comments = []
        
        if not content.strip():
            return comments
        
        file_ext = file_path.split('.')[-1].lower()
        
        # General checks
        comments.extend(self._check_general_issues(file_path, content))
        
        # Language-specific checks
        if file_ext == 'py':
            comments.extend(self._analyze_python(file_path, content))
        elif file_ext in ['js', 'ts']:
            comments.extend(self._analyze_javascript(file_path, content))
        
        return comments
    
    def _check_general_issues(self, file_path: str, content: str) -> List[ReviewComment]:
        """Check for general code issues"""
        comments = []
        lines = content.split('\n')
        
        for i, line in enumerate(lines, 1):
            # Check line length
            if len(line) > 120:
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message=f"Line too long ({len(line)} characters)",
                    severity=Severity.WARNING,
                    rule_id="line_length",
                    suggestion="Consider breaking this line into multiple lines"
                ))
            
            # Check for trailing whitespace
            if line.endswith(' ') or line.endswith('\t'):
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Trailing whitespace detected",
                    severity=Severity.INFO,
                    rule_id="trailing_whitespace"
                ))
            
            # Check for TODO/FIXME comments
            if re.search(r'(TODO|FIXME|HACK)', line, re.IGNORECASE):
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Found TODO/FIXME comment",
                    severity=Severity.INFO,
                    rule_id="todo_comment",
                    suggestion="Consider creating a ticket to track this work"
                ))
        
        return comments
    
    def _analyze_python(self, file_path: str, content: str) -> List[ReviewComment]:
        """Analyze Python-specific issues"""
        comments = []
        
        try:
            tree = ast.parse(content)
            
            # Check for missing docstrings
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    if not ast.get_docstring(node):
                        comments.append(ReviewComment(
                            file_path=file_path,
                            line_number=node.lineno,
                            message=f"{node.__class__.__name__.lower()} '{node.name}' missing docstring",
                            severity=Severity.WARNING,
                            rule_id="missing_docstring",
                            suggestion="Add a docstring to document the purpose and parameters"
                        ))
                    
                    # Check function length
                    if isinstance(node, ast.FunctionDef):
                        func_length = node.end_lineno - node.lineno if node.end_lineno else 0
                        if func_length > 50:
                            comments.append(ReviewComment(
                                file_path=file_path,
                                line_number=node.lineno,
                                message=f"Function '{node.name}' is too long ({func_length} lines)",
                                severity=Severity.WARNING,
                                rule_id="function_length",
                                suggestion="Consider breaking this function into smaller functions"
                            ))
        
        except SyntaxError as e:
            comments.append(ReviewComment(
                file_path=file_path,
                line_number=e.lineno,
                message=f"Syntax error: {e.msg}",
                severity=Severity.ERROR,
                rule_id="syntax_error"
            ))
        
        # Check for common Python issues with regex
        lines = content.split('\n')
        for i, line in enumerate(lines, 1):
            # Check for print statements (should use logging)
            if re.search(r'\bprint\s*\(', line) and 'test' not in file_path.lower():
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Consider using logging instead of print statements",
                    severity=Severity.INFO,
                    rule_id="print_statement",
                    suggestion="Use logger.info() or logger.debug() instead"
                ))
            
            # Check for bare except clauses
            if re.search(r'except\s*:', line):
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Bare except clause",
                    severity=Severity.WARNING,
                    rule_id="bare_except",
                    suggestion="Specify the exception type(s) to catch"
                ))
        
        return comments
    
    def _analyze_javascript(self, file_path: str, content: str) -> List[ReviewComment]:
        """Analyze JavaScript-specific issues"""
        comments = []
        lines = content.split('\n')
        
        for i, line in enumerate(lines, 1):
            # Check for var usage
            if re.search(r'\bvar\s+', line):
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Use 'let' or 'const' instead of 'var'",
                    severity=Severity.WARNING,
                    rule_id="no_var",
                    suggestion="Replace 'var' with 'let' for mutable variables or 'const' for constants"
                ))
            
            # Check for console.log (should be removed in production)
            if re.search(r'console\.log\s*\(', line):
                comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=i,
                    message="Console.log statement found",
                    severity=Severity.INFO,
                    rule_id="console_log",
                    suggestion="Remove console.log or replace with proper logging"
                ))
        
        return comments


class PRReviewAgent:
    """Main PR review agent"""
    
    def __init__(self, adapter: GitServerAdapter, analyzer: CodeAnalyzer):
        self.adapter = adapter
        self.analyzer = analyzer
    
    def review_pr(self, repo_owner: str, repo_name: str, pr_number: str) -> ReviewResult:
        """Review a pull request and return results"""
        logger.info(f"Starting review of PR #{pr_number} in {repo_owner}/{repo_name}")
        
        # Fetch PR information
        pr_info = self.adapter.fetch_pr_info(repo_owner, repo_name, pr_number)
        logger.info(f"Analyzing {len(pr_info.files_changed)} files")
        
        all_comments = []
        
        # Analyze each changed file
        for file_path in pr_info.files_changed:
            try:
                # Skip non-code files
                if not self._is_code_file(file_path):
                    continue
                
                logger.info(f"Analyzing file: {file_path}")
                content = self.adapter.fetch_file_content(
                    repo_owner, repo_name, file_path, pr_info.source_branch
                )
                
                comments = self.analyzer.analyze_file(file_path, content)
                all_comments.extend(comments)
                
            except Exception as e:
                logger.warning(f"Failed to analyze {file_path}: {str(e)}")
                all_comments.append(ReviewComment(
                    file_path=file_path,
                    line_number=None,
                    message=f"Failed to analyze file: {str(e)}",
                    severity=Severity.ERROR,
                    rule_id="analysis_error"
                ))
        
        # Calculate score and generate summary
        score = self._calculate_score(all_comments, pr_info)
        summary = self._generate_summary(all_comments, pr_info, score)
        
        return ReviewResult(
            pr_info=pr_info,
            comments=all_comments,
            score=score,
            summary=summary
        )
    
    def _is_code_file(self, file_path: str) -> bool:
        """Check if file is a code file that should be analyzed"""
        code_extensions = {'.py', '.js', '.ts', '.java', '.cpp', '.c', '.h', '.cs', '.rb', '.go', '.php'}
        return any(file_path.endswith(ext) for ext in code_extensions)
    
    def _calculate_score(self, comments: List[ReviewComment], pr_info: PRInfo) -> float:
        """Calculate a quality score for the PR (0-100)"""
        base_score = 100.0
        
        # Deduct points based on severity
        for comment in comments:
            if comment.severity == Severity.CRITICAL:
                base_score -= 20
            elif comment.severity == Severity.ERROR:
                base_score -= 10
            elif comment.severity == Severity.WARNING:
                base_score -= 5
            elif comment.severity == Severity.INFO:
                base_score -= 1
        
        # Bonus for good practices
        if pr_info.description and len(pr_info.description) > 50:
            base_score += 5  # Good description
        
        if len(pr_info.files_changed) <= 5:
            base_score += 5  # Small focused PR
        
        return max(0, min(100, base_score))
    
    def _generate_summary(self, comments: List[ReviewComment], pr_info: PRInfo, score: float) -> str:
        """Generate a summary of the review"""
        severity_counts = {}
        for comment in comments:
            severity_counts[comment.severity] = severity_counts.get(comment.severity, 0) + 1
        
        summary = f"## PR Review Summary\n\n"
        summary += f"**Score: {score:.1f}/100**\n\n"
        
        if score >= 90:
            summary += "🎉 Excellent work! This PR meets high quality standards.\n\n"
        elif score >= 75:
            summary += "✅ Good work! Minor improvements suggested.\n\n"
        elif score >= 50:
            summary += "⚠️ Some issues found that should be addressed.\n\n"
        else:
            summary += "❌ Several issues found that need attention before merging.\n\n"
        
        summary += f"**Files analyzed:** {len(pr_info.files_changed)}\n"
        summary += f"**Lines changed:** +{pr_info.additions} -{pr_info.deletions}\n\n"
        
        if comments:
            summary += "**Issues found:**\n"
            for severity in [Severity.CRITICAL, Severity.ERROR, Severity.WARNING, Severity.INFO]:
                count = severity_counts.get(severity, 0)
                if count > 0:
                    emoji = {"critical": "🔥", "error": "❌", "warning": "⚠️", "info": "ℹ️"}
                    summary += f"- {emoji[severity.value]} {severity.value.capitalize()}: {count}\n"
        else:
            summary += "No issues found! 🎉\n"
        
        return summary


def create_adapter(server_type: str, base_url: str, token: str) -> GitServerAdapter:
    """Factory function to create the appropriate adapter"""
    if server_type.lower() == 'github':
        return GitHubAdapter(base_url, token)
    elif server_type.lower() == 'gitlab':
        return GitLabAdapter(base_url, token)
    else:
        raise ValueError(f"Unsupported server type: {server_type}")


def main():
    """Main CLI interface"""
    parser = argparse.ArgumentParser(description='PR Review Agent')
    parser.add_argument('--server', choices=['github', 'gitlab'], required=True,
                       help='Git server type')
    parser.add_argument('--url', required=True, help='Git server base URL')
    parser.add_argument('--token', required=True, help='Access token')
    parser.add_argument('--repo', required=True, help='Repository in format owner/name')
    parser.add_argument('--pr', required=True, help='Pull request number')
    parser.add_argument('--post-review', action='store_true',
                       help='Post review comments back to the PR')
    parser.add_argument('--output', help='Output file for review results (JSON)')
    
    args = parser.parse_args()
    
    # Parse repository
    try:
        repo_owner, repo_name = args.repo.split('/')
    except ValueError:
        logger.error("Repository must be in format 'owner/name'")
        return 1
    
    try:
        # Create adapter and analyzer
        adapter = create_adapter(args.server, args.url, args.token)
        analyzer = CodeAnalyzer()
        agent = PRReviewAgent(adapter, analyzer)
        
        # Perform review
        result = agent.review_pr(repo_owner, repo_name, args.pr)
        
        # Output results
        print(result.summary)
        print(f"\nFound {len(result.comments)} issues:")
        for comment in result.comments:
            location = f"{comment.file_path}:{comment.line_number}" if comment.line_number else comment.file_path
            print(f"  {comment.severity.value.upper()}: {location} - {comment.message}")
        
        # Save to file if requested
        if args.output:
            with open(args.output, 'w') as f:
                json.dump(asdict(result), f, indent=2, default=str)
            logger.info(f"Results saved to {args.output}")
        
        # Post review if requested
        if args.post_review:
            success = adapter.post_review(repo_owner, repo_name, args.pr, 
                                        result.comments, result.summary)
            if success:
                logger.info("Review posted successfully")
            else:
                logger.error("Failed to post review")
        
        return 0
        
    except Exception as e:
        logger.error(f"Review failed: {str(e)}")
        return 1


if __name__ == '__main__':
    exit(main())