import copy

import numpy as np
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors

def normalize_diagnoses(ranked_diagnoses):
    normalized_diagnoses = []
    probabilities_sum = 0.0
    for diagnosis in ranked_diagnoses:
        normalized_diagnoses.append(copy.deepcopy(diagnosis))
        probabilities_sum += diagnosis[1]
    for diagnosis in normalized_diagnoses:
        diagnosis[1] = diagnosis[1] / probabilities_sum
    return normalized_diagnoses


def prettyprint_spectrum(activity_matrix, error_vector, components):
    matrix = []
    for i in range(len(activity_matrix)):
        matrix_row = []
        for j in range(len(activity_matrix[i])):
            matrix_row.append(activity_matrix[i][j])
        matrix_row.append(error_vector[i])
        matrix.append(matrix_row)


    # Convert to NumPy array for easier handling
    matrix_np = np.array(matrix)

    # Create a custom color map: 0 → blue, 1 → red
    white_to_red = mcolors.LinearSegmentedColormap.from_list("white_red", ["white", "red"])

    # Matrix dimensions
    n_rows, n_cols = matrix_np.shape

    # Plot
    fig, ax = plt.subplots(figsize=(10, 10))
    im = ax.imshow(matrix_np, cmap=white_to_red, vmin=0.0, vmax=1.0)

    # Set ticks at cell centers
    ax.set_xticks(np.arange(n_cols))
    ax.set_yticks(np.arange(n_rows))

    # Exclude the last column (error column) for counting
    matrix_no_error = matrix_np[:, :-1]  # all rows, all columns except last

    # Count ones per row and per column (excluding last column)
    row_counts = np.sum(matrix_no_error == 1, axis=1)  # shape: (n_rows,)
    col_counts = np.sum(matrix_no_error == 1, axis=0)  # shape: (n_cols-1,)

    # Create row labels with counts: "componentID (count)"
    row_labels = [f"{comp} ({cnt})" for comp, cnt in zip(components, row_counts)]

    # Create column labels with counts for all but last column
    col_labels_main = [f"{comp} ({cnt})" for comp, cnt in zip(components, col_counts)]

    # Custom column labels: 0 to n-2, then "E"
    col_labels = col_labels_main[:] + ["E"]
    ax.set_xticklabels(col_labels, fontsize=10, rotation=90, va='center')
    # Move labels higher above the top row
    ax.tick_params(axis='x', which='major', pad=40)

    # Row labels: just 0 to n_rows - 1
    ax.set_yticklabels(row_labels, fontsize=10)

    # Place ticks on top and left
    ax.tick_params(top=True, bottom=False, labeltop=True, labelbottom=False)
    ax.tick_params(left=True, right=False, labelleft=True, labelright=False)

    # Minor ticks for gridlines between cells
    ax.set_xticks(np.arange(n_cols + 1) - 0.54, minor=True)
    ax.set_yticks(np.arange(n_rows + 1) - 0.54, minor=True)
    ax.grid(which='minor', color='black', linestyle='-', linewidth=1)

    # Thicker separator before last column
    ax.axvline(x=n_cols - 1.5, color='black', linewidth=3)

    # Add the error_vector values to the right of the last column
    for i, val in enumerate(error_vector):
        ax.text(n_cols + 0.1, i, str(val), va='center', ha='left', fontsize=10)

    # Save image
    plt.savefig(f'alg_sfl_based/spectrum.png', bbox_inches='tight', pad_inches=0)
    plt.close()

    print(f"Image saved as 'spectrum.png'")
