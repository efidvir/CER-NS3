
def fuzzy_error__packet_loss(s, ms):
    pl = s["parameters"]["loss_percent"]
    LB = ms["parameter_bounds"]["loss_percent"]["lb"]
    UB = ms["parameter_bounds"]["loss_percent"]["ub"]
    if pl < LB:
        return 0
    elif pl > UB:
        return 1
    else:
        return 1.0 * (pl - LB) / (UB - LB)


fuzzy_errors = {
    "packet_loss": fuzzy_error__packet_loss
}

