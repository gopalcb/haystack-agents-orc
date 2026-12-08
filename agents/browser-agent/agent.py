




def content_generation_pipeline() -> Pipeline:
    main_agent_profile = {
        **load_agent_profiles().get("main-agent", {}),
        **load_agent_context("main-agent")
    }

    agent = create_agent(main_agent_profile, list(build_agent_tools().values()))

    logger.info("[frontier-log] ▪︎ Creating main-agent pipeline")
    pipe = Pipeline()
    pipe.add_component("message_builder", ChatTurn())
    pipe.add_component("agent", agent)
    pipe.connect("message_builder.messages", "agent.messages")

    logger.info("[frontier-log] ▪︎ MAIN_AGENT: Warming up main-agent workflow...")
    pipe.warm_up()  # Warm up and return pipeline
    return pipe