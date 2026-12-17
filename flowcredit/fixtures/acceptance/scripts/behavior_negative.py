from calc import add

try:
    add("2", 3)
except TypeError:
    print("negative control ok")
else:
    raise AssertionError("add() accepted a non-numeric operand; symptom is masked")
