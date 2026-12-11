from incidentops_api.core.llm import get_llm


def main():
    llm = get_llm()

    response = llm.invoke(
        "You are an SRE assistant. Reply with exactly: IncidentOps agent ready."
    )

    print(response.content)


if __name__ == "__main__":
    main()
