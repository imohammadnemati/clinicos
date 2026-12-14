import patient_agent


def test_simple_greetings_are_recognized_without_ai():
    assert patient_agent._is_simple_greeting("سلام")
    assert patient_agent._is_simple_greeting("سلام وقت بخیر")
    assert patient_agent._is_simple_greeting("  HELLO!  ")
    assert not patient_agent._is_simple_greeting("قیمت بوتاکس چقدر است؟")


def test_greeting_reply_is_localized():
    assert "سلام" in patient_agent._greeting_reply("fa")
    assert "Hello" in patient_agent._greeting_reply("en")
