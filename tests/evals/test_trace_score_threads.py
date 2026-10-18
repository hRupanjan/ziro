import trace_score


def test_threads_of_orders_distinct_thread_ids_and_falls_back_to_the_row():
    row = {"thread_id": "a", "turns": [{"index": 0, "thread_id": "a"}, {"index": 1, "thread_id": "b"},
                                       {"index": 2, "thread_id": "b"}]}
    assert trace_score._threads_of(row) == ["a", "b"]
    assert trace_score._threads_of({"thread_id": "a", "turns": [{"index": 0}]}) == ["a"]
