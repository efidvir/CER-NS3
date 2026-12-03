import sympy
import copy


def estimation_and_derivative_functions(diagnosis, spectrum):
    # declare variables
    h = []
    for hj in range(len(spectrum[0][:-1])):
        h.append(sympy.symbols(f'h{hj}'))

    # estimation function
    ef = sympy.Integer(1)
    for row in spectrum:
        comps_prod = sympy.Integer(1)
        e_i = sympy.Float(row[-1])
        for c in diagnosis:
            if row[c] == 1:
                comps_prod = comps_prod * h[c]
        row_comp = e_i * (1-comps_prod) + (1-e_i) * comps_prod
        ef = ef * row_comp

    # derivative functions
    DF = []
    for hi, hvar in enumerate(h):
        df = sympy.diff(ef, hvar)
        DF.append(df)

    return ef, DF, h


def substitute_and_eval(H, lf):
    free_syms = lf.free_symbols
    substitution = {}
    for fs in free_syms:
        substitution[fs] = H[fs.name]
    P = lf.subs(substitution)
    return P


def eval_grad(diagnosis, H, DF):
    Gradients = {}
    for a in diagnosis:
        gradient_value = substitute_and_eval(H, DF[a])
        Gradients[f'h{a}'] = float(gradient_value)
    return Gradients


def update_h(H, Gradients, step, number_of_components):
    information_sent_update_h = 0
    for key in Gradients.keys():
        information_sent_update_h += number_of_components - 1
        if H[key] + step * Gradients[key] > 1.0:
            H[key] = 1.0
        elif H[key] + step * Gradients[key] < 0.0:
            H[key] = 0.0
        else:
            H[key] = H[key] + step * Gradients[key]
    return H, information_sent_update_h


def fuzzy_ranking_function(spectrum, diagnoses, step):
    """
    ranks the diagnoses. for each diagnosis, the diagnoser
    computes a corresponding estimation function
    and then maximizes it
    :param spectrum: the spectrum
    :param diagnoses: the diagnosis list
    :param step: the gradient step
    :return: ranked diagnosis list
    """
    ranked_diagnoses = []
    for diagnosis in diagnoses:
        # initialize H values of the components involved in the diagnosis to 0.5
        # initialize an epsilon value for the stop condition: |P_n(d, H, M) - P_{n-1}(d, H, M)| < epsilon
        # initialize P_{n-1}(d, H, M) to zero (this is an array that holds the probability calculated in the previous iteration)
        # create symbolic local estimation function (E)
        # create symbolic local derivative function (D)
        # while true
        #   calculate P_n(d, H, M)
        #   if condition is reached, abort
        #   calculate gradients
        #   update H
        # print(f'diagnosis {diagnosis} ranking...')

        # initialize H values of the components involved in the diagnosis to 0.5
        H = {}
        for c in diagnosis:
            H[f'h{c}'] = 0.5

        # initialize an epsilon value for the stop condition: |P_n(d, H, LS) - P_{n-1}(d, H, LS)| < epsilon
        epsilon = 0.0005

        # initialize P_{n-1}(d, H, LS) to zero (this is an array that holds the probability calculated in the previous iteration)
        P_arr = [[0.0, {}]]

        # create symbolic local estimation function (E)
        # create symbolic local derivative function (D)
        ef, DF, h = estimation_and_derivative_functions(diagnosis, spectrum)

        # while true
        while True:
            # calculate P_n(d, H, S)
            P = substitute_and_eval(H, ef)
            P = float(P)
            P_arr.append([P, copy.deepcopy(H)])
            # if condition is reached, abort
            if abs(P_arr[-1][0] - P_arr[-2][0]) < epsilon:
                likelihood = P_arr[-1][0]
                H = P_arr[-1][1]
                break
            if P_arr[-1][0] > 1.0:
                likelihood = P_arr[-2][0]
                H = P_arr[-2][1]
                break
            # calculate gradients
            Gradients = eval_grad(diagnosis, H, DF)
            # update H
            number_of_components = len(spectrum[0][:-1])
            H, _ = update_h(H, Gradients, step, number_of_components)
            # print(P_arr)
            # print(H)

        ranked_diagnoses.append([diagnosis, likelihood, H])
        # print(f'diagnosis {diagnosis} rank: [{diagnosis},{likelihood}]')

    return ranked_diagnoses
