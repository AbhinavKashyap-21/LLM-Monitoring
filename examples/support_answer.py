"""One monitored run with a retrieval step and an OpenAI call.

Run it with: python examples/support_answer.py MODEL
"""
import sys

from dotenv import load_dotenv

load_dotenv()  # before anything from Langfuse is used

from langfuse import get_client, observe
from langfuse.openai import OpenAI  # drop-in replacement for `from openai import OpenAI`

from llm_monitoring import RunFailure, monitored_run, setup_tracing

setup_tracing()
client = OpenAI(timeout=30, max_retries=2)


@observe(name="find-documents", as_type="retriever", capture_input=False)
def find_documents(question):
    # Named explicitly, so that arguments added later are not recorded by accident.
    get_client().update_current_span(input=question)
    return ["Refunds are accepted within 30 days."]


def answer(question, *, model, user_id, session_id):
    with monitored_run(
        "answer-support-question", input=question, user_id=user_id, session_id=session_id, tags=["support"]
    ) as run:
        documents = find_documents(question)
        response = client.chat.completions.create(
            name="draft-answer",
            model=model,
            messages=[
                {"role": "system", "content": "Answer from these documents:\n" + "\n".join(documents)},
                {"role": "user", "content": question},
            ],
        )
        text = response.choices[0].message.content
        if not text:
            raise RunFailure("invalid_output", "The model returned no text")
        run.update(output=text)
        return text


if __name__ == "__main__":
    print(answer("Can I get a refund?", model=sys.argv[1], user_id="user-1", session_id="session-1"))
    get_client().flush()  # short scripts must flush before they exit
