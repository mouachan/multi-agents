"""Creates (or migrates) the tables of the LangGraph session store, as the sessions account.

Run by the install job (templates/science/db-job.yaml), never by the agent; same SESSIONS_DB_* settings.
"""
import asyncio

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from langchain_executor import sessions_conninfo


async def main() -> None:
    async with AsyncPostgresSaver.from_conn_string(sessions_conninfo()) as saver:
        await saver.setup()
    print("LangGraph session tables ready")


if __name__ == "__main__":
    asyncio.run(main())
