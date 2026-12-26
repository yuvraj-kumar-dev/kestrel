"""Starter watchlists: public company job boards a new user can begin with (`kestrel watch starter`).

Every board here was fetched successfully by `kestrel discover` when the list was made. Boards
move; `kestrel doctor` reports any that stop answering, and `kestrel watch remove` drops them.
"""

STARTERS: dict[str, tuple[str, list[str]]] = {
    "india-tech": ("Indian product and AI companies (Bengaluru, NCR, Mumbai, remote India)", [
        "lever:cred=CRED", "greenhouse:groww", "lever:meesho=Meesho", "smartrecruiters:swiggy=Swiggy",
        "ashby:atlan=Atlan", "smartrecruiters:freshworks=Freshworks", "lever:zeta=Zeta", "greenhouse:inmobi",
        "greenhouse:observeai", "smartrecruiters:cars24=Cars24", "recruitee:zeotap=Zeotap",
        "smartrecruiters:whatfix=Whatfix", "lever:mindtickle=Mindtickle", "greenhouse:druva", "greenhouse:truefoundry",
        "lever:paytm=Paytm", "keka:niyo=Niyo", "keka:jupiter=Jupiter Money", "keka:signzy=Signzy", "keka:hr=Keka",
        "keka:zluri=Zluri", "keka:superops=SuperOps", "keka:kukufm=Kuku FM", "lever:fampay=FamPay",
        "lever:hevodata=Hevo Data", "lever:pocketfm=Pocket FM", "smartrecruiters:unacademy=Unacademy",
        "greenhouse:sigmoid=Sigmoid", "greenhouse:glance=Glance", "ashby:sarvam=Sarvam AI",
        "ashby:composio=Composio", "greenhouse:rubrik",
    ]),
    "ai-global": ("AI labs, AI infrastructure and developer-tool companies (many hire remotely)", [
        "greenhouse:databricks", "smartrecruiters:glean=Glean", "greenhouse:turing",
        "workable:huggingface=Hugging Face", "ashby:cohere=Cohere", "greenhouse:scaleai",
        "ashby:elevenlabs=ElevenLabs", "ashby:posthog=PostHog", "ashby:supabase=Supabase",
        "ashby:langchain=LangChain", "ashby:pinecone=Pinecone", "ashby:weaviate=Weaviate", "greenhouse:togetherai",
        "ashby:perplexity=Perplexity", "ashby:anyscale=Anyscale", "ashby:modal=Modal", "ashby:runway=Runway",
        "ashby:harvey=Harvey", "ashby:writer=Writer", "ashby:synthesia=Synthesia", "ashby:deepgram=Deepgram",
        "greenhouse:assemblyai", "greenhouse:snorkelai", "greenhouse:labelbox", "ashby:ema=Ema",
        "greenhouse:canonical", "greenhouse:coinbase",
    ]),
}
