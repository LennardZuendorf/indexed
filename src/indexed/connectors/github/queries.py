"""GraphQL query strings for the GitHub connector."""

# What the link graph records about a pull request; one page per nested list.
_PR_LINK_FIELDS = """
        merged
        baseRefName
        mergeCommit { oid }
        commits(first: 100) {
          nodes { commit { oid } }
          pageInfo { hasNextPage endCursor }
        }
        files(first: 100) {
          nodes { path }
          pageInfo { hasNextPage endCursor }
        }
        closingIssuesReferences(first: 50) {
          nodes { number repository { nameWithOwner } }
          pageInfo { hasNextPage endCursor }
        }"""

ISSUES_QUERY = """
query Issues($owner: String!, $name: String!, $first: Int!, $after: String,
              $states: [IssueState!], $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    issues(first: $first, after: $after, states: $states, labels: $labels,
           orderBy: {field: UPDATED_AT, direction: ASC}) {
      nodes {
        id
        number
        title
        body
        state
        url
        updatedAt
        createdAt
        author { login }
        labels(first: 100) { nodes { name } }
        comments(first: 100) {
          nodes { id url author { login } body createdAt }
          pageInfo { hasNextPage endCursor }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

# include_comments=False variant: identical to ISSUES_QUERY but omits the
# comments sub-selection, so a document/comment-count-only run doesn't spend
# GraphQL rate-limit budget fetching text the converter will discard anyway.
ISSUES_QUERY_NO_COMMENTS = """
query Issues($owner: String!, $name: String!, $first: Int!, $after: String,
              $states: [IssueState!], $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    issues(first: $first, after: $after, states: $states, labels: $labels,
           orderBy: {field: UPDATED_AT, direction: ASC}) {
      nodes {
        id
        number
        title
        body
        state
        url
        updatedAt
        createdAt
        author { login }
        labels(first: 100) { nodes { name } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PULL_REQUESTS_QUERY = (
    """
query PullRequests($owner: String!, $name: String!, $first: Int!, $after: String,
                    $states: [PullRequestState!], $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: $first, after: $after, states: $states, labels: $labels,
                 orderBy: {field: UPDATED_AT, direction: ASC}) {
      nodes {
        id
        number
        title
        body
        state
        url
        updatedAt
        createdAt
        author { login }
        labels(first: 100) { nodes { name } }"""
    + _PR_LINK_FIELDS
    + """
        comments(first: 100) {
          nodes { id url author { login } body createdAt }
          pageInfo { hasNextPage endCursor }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
)

PULL_REQUESTS_QUERY_NO_COMMENTS = (
    """
query PullRequests($owner: String!, $name: String!, $first: Int!, $after: String,
                    $states: [PullRequestState!], $labels: [String!]) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: $first, after: $after, states: $states, labels: $labels,
                 orderBy: {field: UPDATED_AT, direction: ASC}) {
      nodes {
        id
        number
        title
        body
        state
        url
        updatedAt
        createdAt
        author { login }
        labels(first: 100) { nodes { name } }"""
    + _PR_LINK_FIELDS
    + """
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
)

PROJECT_ITEMS_QUERY = (
    """
query ProjectItems($login: String!, $number: Int!, $first: Int!, $after: String) {
  organization(login: $login) {
    projectV2(number: $number) {
      items(first: $first, after: $after) {
        nodes {
          id
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
          content {
            __typename
            ... on Issue {
              id number title body state url updatedAt createdAt
              author { login }
              repository { owner { login } name }
              labels(first: 100) { nodes { name } }
              comments(first: 100) {
                nodes { id url author { login } body createdAt }
                pageInfo { hasNextPage endCursor }
              }
            }
            ... on PullRequest {
              id number title body state url updatedAt createdAt
              author { login }
              repository { owner { login } name }
              labels(first: 100) { nodes { name } }"""
    + _PR_LINK_FIELDS
    + """
              comments(first: 100) {
                nodes { id url author { login } body createdAt }
                pageInfo { hasNextPage endCursor }
              }
            }
            ... on DraftIssue {
              title
              body
              createdAt
              updatedAt
            }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""
)

PROJECT_ITEMS_QUERY_NO_COMMENTS = PROJECT_ITEMS_QUERY.replace(
    "\n              comments(first: 100) {\n"
    "                nodes { id url author { login } body createdAt }\n"
    "                pageInfo { hasNextPage endCursor }\n"
    "              }",
    "",
)

# One more page of a thread's comments, addressed by the thread's GraphQL node
# id. The embedded `comments(first: 100)` in the list queries can only ever
# return the first page — nested connections take no cursor in a list
# selection — so every page after the first is a separate follow-up request.
COMMENT_PAGE_QUERY = """
query CommentPage($id: ID!, $first: Int!, $after: String) {
  node(id: $id) {
    ... on Issue {
      comments(first: $first, after: $after) {
        nodes { id url author { login } body createdAt }
        pageInfo { hasNextPage endCursor }
      }
    }
    ... on PullRequest {
      comments(first: $first, after: $after) {
        nodes { id url author { login } body createdAt }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

# User-owned (not organization-owned) Projects v2 use the identical shape under `user(login:)`.
PROJECT_ITEMS_QUERY_USER = PROJECT_ITEMS_QUERY.replace(
    "organization(login: $login)", "user(login: $login)"
)
PROJECT_ITEMS_QUERY_USER_NO_COMMENTS = PROJECT_ITEMS_QUERY_NO_COMMENTS.replace(
    "organization(login: $login)", "user(login: $login)"
)


def without_link_fields(query: str) -> str:
    """Return ``query`` as it was before the link graph asked for more."""
    return query.replace(_PR_LINK_FIELDS, "")


# --- Partial sync ------------------------------------------------------------
# Listings hold only what a change token needs. `state` is aliased wherever two
# types share a selection set: their enums differ, so the fields cannot merge.

VIEWER_QUERY = """
query Viewer {
  viewer { login }
}
"""

_LATEST_COMMENT = (
    "comments(last: 1, orderBy: {field: UPDATED_AT, direction: ASC}) "
    "{ totalCount nodes { updatedAt } }"
)

_TOKEN_FIELDS = """
  id number updatedAt
  repository { nameWithOwner }
  labels(first: 100) { nodes { name } }
  %(comments)s
"""


def issue_tokens_query(comments: bool) -> str:
    fields = _TOKEN_FIELDS % {"comments": _LATEST_COMMENT if comments else ""}
    return f"""
query IssueTokens($owner: String!, $name: String!, $first: Int!, $after: String,
                  $states: [IssueState!], $labels: [String!]) {{
  repository(owner: $owner, name: $name) {{
    issues(first: $first, after: $after, states: $states, labels: $labels,
           orderBy: {{field: UPDATED_AT, direction: ASC}}) {{
      nodes {{ {fields} }}
      pageInfo {{ hasNextPage endCursor }}
    }}
  }}
}}
"""


def pull_request_tokens_query(comments: bool) -> str:
    fields = _TOKEN_FIELDS % {"comments": _LATEST_COMMENT if comments else ""}
    return f"""
query PullRequestTokens($owner: String!, $name: String!, $first: Int!,
                        $after: String, $states: [PullRequestState!],
                        $labels: [String!]) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(first: $first, after: $after, states: $states, labels: $labels,
                 orderBy: {{field: UPDATED_AT, direction: ASC}}) {{
      nodes {{ {fields} }}
      pageInfo {{ hasNextPage endCursor }}
    }}
  }}
}}
"""


_FIELD_VALUES = """
  fieldValues(first: 50) {
    nodes {
      ... on ProjectV2ItemFieldSingleSelectValue {
        name
        field { ... on ProjectV2FieldCommon { name } }
      }
      ... on ProjectV2ItemFieldTextValue {
        text
        field { ... on ProjectV2FieldCommon { name } }
      }
    }
  }
"""


def project_tokens_query(owner_kind: str, comments: bool) -> str:
    """``owner_kind`` is ``organization`` or ``user``."""
    fields = _TOKEN_FIELDS % {"comments": _LATEST_COMMENT if comments else ""}
    name = "ProjectTokens" if owner_kind == "organization" else "ProjectTokensUser"
    return f"""
query {name}($login: String!, $number: Int!, $first: Int!, $after: String) {{
  {owner_kind}(login: $login) {{
    projectV2(number: $number) {{
      items(first: $first, after: $after) {{
        nodes {{
          id type updatedAt
          {_FIELD_VALUES}
          content {{
            __typename
            ... on Issue {{ {fields} }}
            ... on PullRequest {{ {fields} }}
            ... on DraftIssue {{ updatedAt }}
          }}
        }}
        pageInfo {{ hasNextPage endCursor }}
      }}
    }}
  }}
}}
"""


def nodes_query(comments: bool) -> str:
    thread = (
        """comments(first: 100) {
      nodes { id url author { login } body createdAt }
      pageInfo { hasNextPage endCursor }
    }"""
        if comments
        else ""
    )
    fields = f"""
    id number title body url updatedAt createdAt
    author {{ login }}
    repository {{ nameWithOwner }}
    labels(first: 100) {{ nodes {{ name }} }}
    {thread}
"""
    return f"""
query Nodes($ids: [ID!]!) {{
  nodes(ids: $ids) {{
    __typename
    ... on Issue {{ issueState: state {fields} }}
    ... on PullRequest {{ prState: state {fields}{_PR_LINK_FIELDS} }}
    ... on ProjectV2Item {{
      id
      content {{
        __typename
        ... on DraftIssue {{ title body createdAt updatedAt }}
      }}
    }}
  }}
}}
"""


REPOSITORY_PROBE_QUERY = """
query RepositoryProbe($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { nameWithOwner }
}
"""

_PROJECT_REF = """
  project {
    number
    owner {
      ... on Organization { login }
      ... on User { login }
    }
  }
"""


PULL_REQUEST_PROBE_QUERY = """
query PullRequestProbe($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { pullRequests(first: 1) { nodes { number } } }
}
"""


def confirm_item_query(board: bool) -> str:
    """``board`` asks for memberships, which needs the `read:project` scope."""
    membership = (
        f"""projectItems(first: 100, includeArchived: false) {{
        nodes {{ isArchived {_PROJECT_REF} }}
        pageInfo {{ hasNextPage }}
      }}"""
        if board
        else ""
    )
    fields = f"""
      number
      repository {{ nameWithOwner }}
      labels(first: 100) {{ nodes {{ name }} }}
      {membership}
"""
    return f"""
query ConfirmItem($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    nameWithOwner
    issueOrPullRequest(number: $number) {{
      __typename
      ... on Issue {{ issueState: state {fields} }}
      ... on PullRequest {{ prState: state {fields} }}
    }}
  }}
}}
"""


CONFIRM_DRAFT_QUERY = f"""
query ConfirmDraft($id: ID!) {{
  node(id: $id) {{
    ... on ProjectV2Item {{ type isArchived {_PROJECT_REF} }}
  }}
}}
"""
