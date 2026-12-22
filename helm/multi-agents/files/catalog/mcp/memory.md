# Long-term Memory MCP Server

**MCP Server Summary:**
The long-term memory of the Science Agent: lessons learnt from its mistakes, kept in PostgreSQL +
pgvector and used only once a person has validated them. The memory outlives the agent's sandbox
and, behind the MCP Gateway, an agent of any framework can read it.

## Features
- `search_lessons(query, limit)`: the **validated** lessons closest to a question (pgvector semantic
  search, the same nomic embeddings as the other servers); proposed or rejected lessons are never
  returned
- `propose_lesson(title, lesson, evidence)`: stores a lesson with the status **proposed**. No tool can
  validate it
- **Human validation:** a person validates or rejects each proposed lesson in the chat; the decision
  is recorded as human feedback on the MLflow trace
- **Clean lessons:** instructions hidden in a lesson are removed and personal data masked when it is
  written, so the text the agent reads again is clean
- Its own PostgreSQL account: read and add lessons, nothing else (no update, no delete, no other table)

## Used by
Science Agent (Recherche profile): its code searches the lessons before each answer, the model
proposes one after correcting a failed calculation.
