import unicodedata


def edit_distance(expected, actual):
    previous = list(range(len(actual) + 1))
    for index, token in enumerate(expected, 1):
        current = [index]
        for other, value in enumerate(actual, 1):
            current.append(
                min(current[-1] + 1, previous[other] + 1, previous[other - 1] + (token != value))
            )
        previous = current
    return previous[-1]


def transcript_metrics(reference, hypothesis):
    reference = unicodedata.normalize("NFKC", reference).casefold()
    hypothesis = unicodedata.normalize("NFKC", hypothesis).casefold()
    return {
        "wer": edit_distance(reference.split(), hypothesis.split())
        / max(1, len(reference.split())),
        "cer": edit_distance(reference, hypothesis) / max(1, len(reference)),
        "accuracy_verified": False,
    }
