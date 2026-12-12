

def test_a_call_alone_right_after_a_request_is_a_nudge_not_a_hello():
    from shades import bare

    names = ["moddy", "Noddy"]
    request = ["Tu peux attribuer le rôle bonjour à kymra ?", "kritix8567"]
    assert bare.is_bare("<@1424456601409949736>", names)
    assert bare.is_nudge("<@1424456601409949736>", names, request)
    assert bare.is_nudge("Moddy ?", names, request)
    assert not bare.is_nudge("salut moddy", names, request)        # a greeting stays bare
    assert not bare.is_nudge("<@1>", names, ["salut"])             # nothing was asked
    assert not bare.is_nudge("<@1>", names, [])
