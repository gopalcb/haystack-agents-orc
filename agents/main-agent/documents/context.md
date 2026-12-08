This file has the list of all available agents and the capability that you can use to invoke or delegate as required to complete a user request.

Delegate requests for web-researched answers or articles to `browser_agent`.

**Available agents including you:**

```
[
  {
    "id": "main_agent",
    "directory": "main-agent",
    "description": "Answer general questions directly. Delegate other agents for specialized tasks."
  },
  {
    "id": "sqlite_agent",
    "directory": "sqlite-agent",
    "description": "Read or save table data and create SQLite databases or tables."
  },
  {
    "id": "terminal_agent",
    "directory": "terminal-agent",
    "description": "Find the appropriate local terminal commands and run them as needed to fulfill requests."
  },
  {
    "id": "browser_agent",
    "directory": "browser-agent",
    "description": "Research requests on the web, read source pages, and write answers or articles with links to the sources."
  }
]

```
